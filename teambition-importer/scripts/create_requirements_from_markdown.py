"""Preview or create project requirements and subtasks from a Markdown breakdown."""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from parse_interface_subtasks import parse_breakdown


REQUIRED_CONFIG = (
    "tasklist_id", "stage_id", "taskflowstatus_id",
    "requirement_scenario_id", "subtask_scenario_id", "executor_id",
)


def resolve_mcp_server_path(value: str | Path | None = None) -> Path:
    """Resolve the Teambition MCP server script from an explicit or sibling skill."""
    configured = str(value or os.getenv("TB_MCP_SKILL_DIR", "")).strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file():
            return candidate.resolve()
        return (candidate / "scripts" / "teambition_mcp_server.py").resolve()

    return (
        Path(__file__).resolve().parents[2]
        / "teambition-mcp"
        / "scripts"
        / "teambition_mcp_server.py"
    ).resolve()


def load_mcp_server(value: str | Path | None = None) -> Any:
    """Load the sibling MCP implementation without starting its stdio server."""
    server_path = resolve_mcp_server_path(value)
    if not server_path.is_file():
        raise RuntimeError(
            f"找不到 Teambition MCP 服务：{server_path}。"
            "请设置 TB_MCP_SKILL_DIR 或 --mcp-skill-dir 指向 teambition-mcp 技能目录。"
        )
    spec = importlib.util.spec_from_file_location("teambition_mcp_server", server_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 Teambition MCP 服务：{server_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def normalize(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def load_input(document: Path, config_path: Path | None, selected: list[str]) -> tuple[list[dict], dict]:
    items = parse_breakdown(document)
    if not items:
        raise ValueError("拆解文档未解析出需求")
    seen: set[str] = set()
    for item in items:
        title = normalize(item.get("title"))
        children = [normalize(x) for x in item.get("subtasks", [])]
        if not title or title in seen or not children or any(not x for x in children):
            raise ValueError("需求标题为空或重复，或子任务为空")
        if len(children) != len(set(children)):
            raise ValueError(f"需求包含重复子任务：{title}")
        seen.add(title)
    if selected:
        selected_names = {normalize(x) for x in selected}
        if not selected_names or "" in selected_names or not selected_names.issubset(seen):
            raise ValueError("指定的需求标题在文档中不存在")
        items = [item for item in items if normalize(item["title"]) in selected_names]

    if config_path is None:
        return items, {}
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("配置必须是 JSON 对象")
    for key in REQUIRED_CONFIG:
        if not isinstance(config.get(key), str) or not config[key].strip():
            raise ValueError(f"缺少配置：{key}")
    if "sprint_id" in config and (not isinstance(config["sprint_id"], str) or not config["sprint_id"].strip()):
        raise ValueError("sprint_id 必须是非空字符串")
    fields = config.get("custom_fields", [])
    if not isinstance(fields, list):
        raise ValueError("custom_fields 必须是数组")
    field_ids: set[str] = set()
    for field in fields:
        if not isinstance(field, dict) or not isinstance(field.get("_customfieldId"), str) or not field["_customfieldId"].strip():
            raise ValueError("自定义字段必须包含 _customfieldId")
        if not isinstance(field.get("type"), str) or not field["type"].strip() or not isinstance(field.get("value"), list) or not field["value"]:
            raise ValueError("自定义字段必须包含类型和非空 value 数组")
        if field["_customfieldId"] in field_ids:
            raise ValueError("自定义字段 ID 重复")
        field_ids.add(field["_customfieldId"])
    return items, config


def get_detail(client: Any, task_id: str, headers: dict) -> dict:
    response = client.get(f"/api/tasks/{task_id}", headers=headers)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or data.get("_id") != task_id:
        raise RuntimeError(f"任务详情无效：{task_id}")
    return data


def collect_tasks(client: Any, project_id: str, headers: dict) -> list[dict]:
    """Fetch every page; incomplete results must never be used for deduplication."""
    tasks: dict[str, dict] = {}
    for done in ("false", "true"):
        token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(1000):
            params = {"_projectId": project_id, "isDone": done, "pageSize": "100"}
            if token:
                params["pageToken"] = token
            response = client.get("/api/v2/tasks", params=params, headers=headers)
            response.raise_for_status()
            page = response.json()
            if not isinstance(page, dict) or not isinstance(page.get("result"), list):
                raise RuntimeError("项目任务分页结果无效")
            for task in page["result"]:
                if not isinstance(task, dict) or not task.get("_id"):
                    raise RuntimeError("项目任务缺少 ID，无法安全去重")
                tasks[str(task["_id"])] = task
            next_token = page.get("nextPageToken")
            if not next_token:
                break
            token = str(next_token)
            if token in seen_tokens:
                raise RuntimeError("项目任务分页循环，无法安全去重")
            seen_tokens.add(token)
        else:
            raise RuntimeError("项目任务超过分页上限，无法安全去重")
    return list(tasks.values())


def resolve_project(client: Any, org_id: str, name: str, headers: dict) -> str:
    """Prefer an exact name, otherwise accept one unique containing name."""
    wanted = normalize(name)
    if not wanted:
        raise RuntimeError("项目名称不能为空")
    exact: set[str] = set()
    containing: set[str] = set()
    token: str | None = None
    seen_tokens: set[str] = set()
    for _ in range(1000):
        params = {"selectBy": "joined", "orderBy": "name", "pageSize": "100", "_organizationId": org_id}
        if token:
            params["pageToken"] = token
        response = client.get("/api/v2/projects", params=params, headers=headers)
        response.raise_for_status()
        page = response.json()
        if not isinstance(page, dict) or not isinstance(page.get("result"), list):
            raise RuntimeError("项目分页结果无效")
        for project in page["result"]:
            project_name = normalize(project.get("name")) if isinstance(project, dict) else ""
            if isinstance(project, dict) and not project.get("isArchived") and wanted in project_name:
                if not project.get("_id"):
                    raise RuntimeError("匹配项目缺少 ID")
                containing.add(str(project["_id"]))
                if project_name == wanted:
                    exact.add(str(project["_id"]))
        next_token = page.get("nextPageToken")
        if not next_token:
            break
        token = str(next_token)
        if token in seen_tokens:
            raise RuntimeError("项目分页循环，无法安全匹配")
        seen_tokens.add(token)
    else:
        raise RuntimeError("项目分页超过上限，无法安全匹配")
    candidates = exact or containing
    if len(candidates) != 1:
        raise RuntimeError(f"项目名称未唯一匹配：{name}（匹配 {len(candidates)} 项）")
    return next(iter(candidates))


def resolve_sprint(client: Any, project_id: str, name: str, headers: dict) -> str:
    response = client.get(f"/api/projects/{project_id}/sprints", headers=headers)
    response.raise_for_status()
    data = response.json()
    sprints = data if isinstance(data, list) else data.get("result") if isinstance(data, dict) else None
    if not isinstance(sprints, list):
        raise RuntimeError("项目迭代查询结果无效")
    matches = {str(s["_id"]) for s in sprints if isinstance(s, dict) and s.get("_id")
               and normalize(s.get("name")) == normalize(name)}
    if len(matches) != 1:
        raise RuntimeError(f"迭代名称未唯一匹配：{name}（匹配 {len(matches)} 项）")
    return next(iter(matches))


def resolve_project_config(client: Any, org_id: str, project_id: str, category: str, user_id: str) -> dict:
    """Resolve scenario and category IDs from exact project data; never guess options."""
    if not user_id:
        raise RuntimeError("当前登录用户缺少 ID")
    headers = {"Content-Type": "application/json", "X-Tenant-Id": org_id}
    response = client.get(f"/api/v2/projects/{project_id}/scenariofieldconfigs", headers=headers)
    response.raise_for_status()
    data = response.json()
    scenarios = data if isinstance(data, list) else data.get("result") if isinstance(data, dict) else None
    if not isinstance(scenarios, list):
        raise RuntimeError("项目场景配置结果无效")
    story = [x for x in scenarios if isinstance(x, dict) and x.get("proTemplateConfigType") == "story" and x.get("_id")]
    subtask = [x for x in scenarios if isinstance(x, dict) and x.get("proTemplateConfigType") == "subtask" and x.get("_id")]
    if len(story) != 1 or len(subtask) != 1:
        raise RuntimeError("需求或子任务场景未唯一匹配，请核实项目配置")
    story_id, subtask_id = str(story[0]["_id"]), str(subtask[0]["_id"])
    scenario_fields = story[0].get("scenariofields")
    if not isinstance(scenario_fields, list):
        raise RuntimeError("需求场景未返回字段配置")
    category_fields: set[str] = set()
    for field in scenario_fields:
        if not isinstance(field, dict) or field.get("fieldType") != "customfield" or not field.get("_customfieldId"):
            continue
        field_id = str(field["_customfieldId"])
        meta_response = client.get(f"/api/customfields/{field_id}", headers=headers)
        meta_response.raise_for_status()
        meta = meta_response.json()
        if not isinstance(meta, dict):
            raise RuntimeError("自定义字段元信息无效")
        if normalize(meta.get("name") or meta.get("label")) == "需求分类" and meta.get("type") == "commongroup":
            category_fields.add(field_id)
    if len(category_fields) != 1:
        raise RuntimeError("需求分类字段未唯一匹配，请核实项目配置")
    category_field_id = next(iter(category_fields))

    options: set[str] = set()
    initial_configs: set[tuple[str, str, str]] = set()
    for task in collect_tasks(client, project_id, headers):
        if not task.get("_projectId"):
            raise RuntimeError("项目任务缺少项目 ID，无法安全解析分类")
        if task.get("_projectId") != project_id:
            continue
        for field in task.get("customfields") or []:
            if not isinstance(field, dict) or field.get("_customfieldId") != category_field_id:
                continue
            for value in field.get("value") or []:
                if isinstance(value, dict) and normalize(value.get("title")) == normalize(category) and value.get("_id"):
                    options.add(str(value["_id"]))
        if task.get("isDone") or task.get("_scenariofieldconfigId") != story_id:
            continue
        detail = get_detail(client, str(task["_id"]), headers)
        status = detail.get("taskflowstatus")
        if not isinstance(status, dict) or status.get("kind") != "start":
            continue
        parts = (detail.get("_tasklistId"), detail.get("_stageId"), detail.get("_taskflowstatusId"))
        if all(parts):
            initial_configs.add(tuple(str(x) for x in parts))
    if len(options) != 1:
        raise RuntimeError(f"需求分类未在项目已有任务中唯一匹配：{category}（匹配 {len(options)} 项）")
    if len(initial_configs) != 1:
        raise RuntimeError("项目初始任务列表、阶段和状态未唯一匹配，请核实项目配置")
    tasklist_id, stage_id, status_id = next(iter(initial_configs))
    return {
        "tasklist_id": tasklist_id, "stage_id": stage_id, "taskflowstatus_id": status_id,
        "requirement_scenario_id": story_id, "subtask_scenario_id": subtask_id,
        "executor_id": user_id,
        "custom_fields": [{"_customfieldId": category_field_id, "type": "commongroup",
                           "value": [{"_id": next(iter(options)), "title": category.strip()}]}],
    }


def resolve_people_fields(
    client: Any, server: Any, project_id: str, config: dict,
    proposer: str | None, product_manager: str | None,
) -> dict:
    """Apply explicit people or project defaults before any task is created."""
    headers = {"Content-Type": "application/json", "X-Tenant-Id": server.ORG_ID}
    response = client.get(f"/api/v2/projects/{project_id}/scenariofieldconfigs", headers=headers)
    response.raise_for_status()
    data = response.json()
    scenarios = data if isinstance(data, list) else data.get("result") if isinstance(data, dict) else None
    if not isinstance(scenarios, list):
        raise RuntimeError("项目场景配置结果无效")
    stories = [x for x in scenarios if isinstance(x, dict) and x.get("_id") == config["requirement_scenario_id"] and x.get("proTemplateConfigType") == "story"]
    if len(stories) != 1 or not isinstance(stories[0].get("scenariofields"), list):
        raise RuntimeError("指定需求场景不属于项目或字段配置不可用")

    defaults = server._get_default_proposer_config(client, project_id) or {}
    proposer_field_name = normalize(defaults.get("proposer_custom_field_name") or "提出人")
    by_name: dict[str, list[dict]] = {}
    for field in stories[0]["scenariofields"]:
        if not isinstance(field, dict) or field.get("fieldType") != "customfield" or not field.get("_customfieldId"):
            continue
        field_id = str(field["_customfieldId"])
        meta_response = client.get(f"/api/v2/customfields/{field_id}", headers=headers)
        meta_response.raise_for_status()
        meta = meta_response.json()
        if not isinstance(meta, dict) or not normalize(meta.get("name") or meta.get("label")):
            raise RuntimeError("自定义字段元信息缺少名称，无法安全匹配")
        field_name = normalize(meta.get("name") or meta.get("label"))
        by_name.setdefault(field_name, []).append({**meta, "_id": field_id})

    requested_names = (proposer_field_name, "产品经理")
    if requested_names[0] == requested_names[1]:
        raise RuntimeError("提出人和产品经理字段不能相同")
    chosen: dict[str, dict] = {}
    for field_name in requested_names:
        matches = by_name.get(field_name, [])
        if len(matches) != 1:
            raise RuntimeError(f"字段未唯一匹配：{field_name}（匹配 {len(matches)} 项）")
        chosen[field_name] = matches[0]

    existing = {x["_customfieldId"]: x for x in config.get("custom_fields", [])}
    default_name = normalize(defaults.get("name"))
    rules = defaults.get("proposer_custom_field_rules") or {}
    if not isinstance(rules, dict):
        raise RuntimeError("项目默认字段规则无效")
    logged_in = server._logged_in_user or {}
    if str(logged_in.get("_id") or "") == config["executor_id"]:
        executor_name = normalize(logged_in.get("name"))
    elif str(defaults.get("executor_user_id") or "") == config["executor_id"]:
        executor_name = normalize(defaults.get("executorname"))
    else:
        executor_name = ""

    def project_default_manager() -> str:
        rule = normalize(rules.get("产品经理"))
        if not rule:
            return ""
        if rule.lower() in ("executorname", "executor", "执行者", "登录用户") and not executor_name:
            raise RuntimeError("无法确定产品经理规则中的执行者名称")
        return normalize(server._resolve_rule_text_value(rule, default_name, executor_name, ""))

    people = (
        (proposer_field_name, proposer, lambda: default_name),
        ("产品经理", product_manager, project_default_manager),
    )
    for field_name, explicit_name, default_value in people:
        meta = chosen[field_name]
        field_id = str(meta["_id"])
        if explicit_name is None and field_id in existing:
            continue
        person = normalize(explicit_name if explicit_name is not None else default_value())
        if not person:
            raise RuntimeError(f"项目未配置{field_name}默认值，请明确指定")
        field_type = str(meta.get("type") or "").strip()
        if field_type == "lookup":
            member_response = client.get(
                f"/api/organizations/{server.ORG_ID}/members/search",
                params={"q": person}, headers=headers,
            )
            member_response.raise_for_status()
            payload = member_response.json()
            candidates = payload if isinstance(payload, list) else payload.get("result", payload.get("members", [])) if isinstance(payload, dict) else []
            if not isinstance(candidates, list):
                raise RuntimeError(f"{field_name}成员查询结果无效")
            ids = {str(x.get("_id") or x.get("_memberId")) for x in candidates
                   if isinstance(x, dict) and normalize(x.get("name")) == person and (x.get("_id") or x.get("_memberId"))}
            if len(ids) != 1:
                raise RuntimeError(f"{field_name}成员未唯一匹配（匹配 {len(ids)} 项）")
            values = [{"_id": next(iter(ids)), "title": person}]
        elif field_type == "dropDown":
            choices = meta.get("choices")
            if not isinstance(choices, list):
                raise RuntimeError(f"{field_name}选项不可用")
            ids = {str(x["_id"]) for x in choices if isinstance(x, dict) and x.get("_id")
                   and normalize(x.get("value") or x.get("title")) == person}
            if len(ids) != 1:
                raise RuntimeError(f"{field_name}选项未唯一匹配（匹配 {len(ids)} 项）")
            values = [{"_id": next(iter(ids)), "title": person}]
        elif field_type == "text":
            values = [{"title": person}]
        else:
            raise RuntimeError(f"{field_name}字段类型不支持自动解析：{field_type or '未知'}")
        existing[field_id] = {"_customfieldId": field_id, "type": field_type, "value": values}
    return {**config, "custom_fields": list(existing.values())}


def field_value_matches(actual: object, expected: object) -> bool:
    """Read-back can include metadata such as description in addition to ID and title."""
    if not isinstance(actual, list) or not isinstance(expected, list) or len(actual) != len(expected):
        return False
    return all(isinstance(a, dict) and isinstance(e, dict) and all(a.get(k) == v for k, v in e.items())
               for a, e in zip(actual, expected))


def matching_parents(client: Any, project_id: str, title: str, headers: dict) -> list[dict]:
    matches = []
    for task in collect_tasks(client, project_id, headers):
        if normalize(task.get("content")) != normalize(title):
            continue
        detail = get_detail(client, str(task["_id"]), headers)
        if not detail.get("_projectId"):
            raise RuntimeError("同名任务详情缺少项目 ID，无法安全去重")
        if detail["_projectId"] != project_id:
            continue
        if not detail.get("_ancestorId") and not detail.get("ancestorIds"):
            matches.append(detail)
    return matches


def validate_parent(parent: dict, item: dict, project_id: str, config: dict) -> None:
    if parent.get("_projectId") != project_id or normalize(parent.get("content")) != normalize(item["title"]):
        raise RuntimeError("父需求项目或标题不匹配")
    if normalize(parent.get("note")) != normalize(item.get("acceptance")):
        raise RuntimeError(f"同名需求的备注不一致：{item['title']}")
    sprint = parent.get("sprint") if isinstance(parent.get("sprint"), dict) else {}
    if config.get("sprint_id") and (parent.get("_sprintId") or sprint.get("_id")) != config["sprint_id"]:
        raise RuntimeError(f"同名需求的迭代不一致：{item['title']}")
    existing = {f.get("_customfieldId"): f for f in parent.get("customfields", []) if isinstance(f, dict)}
    for field in config.get("custom_fields", []):
        actual = existing.get(field["_customfieldId"])
        if actual and actual.get("value") and not field_value_matches(actual.get("value"), field["value"]):
            raise RuntimeError(f"同名需求的自定义字段不一致：{item['title']}")


def child_titles(parent: dict) -> set[str]:
    children = parent.get("subtasks")
    if not isinstance(children, list):
        raise RuntimeError("父需求未返回子任务列表，无法安全去重")
    titles = [normalize(child.get("content")) for child in children if isinstance(child, dict)]
    if len(titles) != len(children) or not all(titles) or len(set(titles)) != len(titles):
        raise RuntimeError("父需求子任务数据无效或存在重名")
    return set(titles)


def emit(event: str, **values: Any) -> None:
    print(json.dumps({"event": event, **values}, ensure_ascii=False), flush=True)


def preflight(
    client: Any, org_id: str, project_id: str, items: list[dict], config: dict,
    item_configs: dict[str, dict] | None = None,
) -> None:
    headers = {"Content-Type": "application/json", "X-Tenant-Id": org_id}
    for item in items:
        current_config = item_configs[normalize(item["title"])] if item_configs is not None else config
        matches = matching_parents(client, project_id, item["title"], headers)
        if len(matches) > 1:
            raise RuntimeError(f"存在多个同名需求：{item['title']}")
        if matches:
            validate_parent(matches[0], item, project_id, current_config)
            child_titles(matches[0])


def execute(
    client: Any, org_id: str, project_id: str, items: list[dict], config: dict,
    item_configs: dict[str, dict] | None = None,
) -> None:
    headers = {"Content-Type": "application/json", "X-Tenant-Id": org_id}
    preflight(client, org_id, project_id, items, config, item_configs)
    for item in items:
        current_config = item_configs[normalize(item["title"])] if item_configs is not None else config
        fields = current_config.get("custom_fields", [])
        matches = matching_parents(client, project_id, item["title"], headers)
        if len(matches) > 1:
            raise RuntimeError(f"存在多个同名需求：{item['title']}")
        created_parent = False
        if matches:
            parent = matches[0]
            validate_parent(parent, item, project_id, current_config)
        else:
            payload = {
                "content": item["title"], "note": item.get("acceptance", ""), "priority": -10,
                "_projectId": project_id, "_tasklistId": current_config["tasklist_id"],
                "_stageId": current_config["stage_id"], "_taskflowstatusId": current_config["taskflowstatus_id"],
                "_scenariofieldconfigId": current_config["requirement_scenario_id"],
                "_executorId": current_config["executor_id"],
            }
            if current_config.get("sprint_id"):
                payload["_sprintId"] = current_config["sprint_id"]
            response = client.post("/api/v2/tasks", json=payload, headers={**headers, "x-request-id": str(uuid.uuid4())})
            response.raise_for_status()
            created = response.json()
            if not isinstance(created, dict) or not created.get("_id"):
                raise RuntimeError("创建需求响应缺少 ID，请人工核查后再重试")
            parent_id = str(created["_id"])
            emit("requirement_created", title=item["title"], id=parent_id)
            parent = get_detail(client, parent_id, headers)
            validate_parent(parent, item, project_id, {**current_config, "custom_fields": []})
            created_parent = True

        parent_id = str(parent["_id"])
        existing = {f.get("_customfieldId"): f for f in parent.get("customfields", []) if isinstance(f, dict)}
        for field in fields:
            current_value = existing.get(field["_customfieldId"], {}).get("value")
            if field_value_matches(current_value, field["value"]) or (current_value and not created_parent):
                continue
            response = client.put(f"/api/tasks/{parent_id}/customfields", json=field, headers=headers)
            response.raise_for_status()
            emit("field_updated", id=parent_id, field_id=field["_customfieldId"])

        for title in item["subtasks"]:
            parent = get_detail(client, parent_id, headers)
            validate_parent(parent, item, project_id, current_config)
            if normalize(title) in child_titles(parent):
                continue
            payload = {
                "ancestorIds": [], "objectType": "task", "isDone": False, "isRedo": False,
                "content": title, "note": "", "priority": -10, "involveMembers": [],
                "subtaskCount": {"total": 0, "done": 0},
                "workTime": {"totalTime": 0, "usedTime": 0, "unit": "minute"},
                "_ancestorId": parent_id, "_creatorId": current_config["executor_id"],
                "_executorId": current_config["executor_id"], "_projectId": project_id,
                "_organizationId": None, "_tasklistId": current_config["tasklist_id"],
                "_stageId": current_config["stage_id"], "_taskflowstatusId": current_config["taskflowstatus_id"],
                "_scenariofieldconfigId": current_config["subtask_scenario_id"], "visible": "members", "isVisible": True,
            }
            response = client.post("/api/tasks", json=payload, headers={**headers, "x-request-id": str(uuid.uuid4())})
            response.raise_for_status()
            child = response.json()
            if not isinstance(child, dict) or not child.get("_id"):
                raise RuntimeError("创建子任务响应缺少 ID，请人工核查后再重试")
            emit("subtask_created", title=title, id=child["_id"], parent_id=parent_id)
            if parent_id not in (child.get("ancestorIds") or []):
                raise RuntimeError(f"子任务未保留父子关系：{child['_id']}")

        parent = get_detail(client, parent_id, headers)
        validate_parent(parent, item, project_id, current_config)
        expected = {normalize(x) for x in item["subtasks"]}
        if not expected.issubset(child_titles(parent)):
            raise RuntimeError(f"子任务回读校验失败：{item['title']}")
        actual_fields = {f.get("_customfieldId"): f.get("value") for f in parent.get("customfields", []) if isinstance(f, dict)}
        if any(not field_value_matches(actual_fields.get(f["_customfieldId"]), f["value"]) for f in fields):
            raise RuntimeError(f"自定义字段回读校验失败：{item['title']}")
        emit("verified", title=item["title"], id=parent_id, subtasks=len(expected))


def main() -> int:
    parser = argparse.ArgumentParser(description="按拆解文档预览或创建需求及子任务")
    parser.add_argument("--document", type=Path, required=True, help="拆解 Markdown 文件")
    project = parser.add_mutually_exclusive_group()
    project.add_argument("--project-name", help="表格未指定时使用的项目完整名称")
    project.add_argument("--project-id", help="目标项目 ID（配合 --config 使用）")
    parser.add_argument("--category", help="表格未指定时使用的需求分类名称")
    parser.add_argument("--sprint", help="表格未指定时使用的迭代名称")
    parser.add_argument("--config", type=Path, help="项目参数 JSON 文件（配合 --project-id 使用）")
    parser.add_argument("--proposer", help="明确指定提出人；不传时使用项目默认规则")
    parser.add_argument("--product-manager", help="明确指定产品经理；不传时使用项目默认规则")
    parser.add_argument("--title", action="append", default=[], help="要处理的需求标题，可多次指定")
    parser.add_argument("--apply", action="store_true", help="执行远程创建；默认只在本地预览")
    parser.add_argument(
        "--mcp-skill-dir",
        help="teambition-mcp 技能目录或服务脚本路径；默认读取 TB_MCP_SKILL_DIR 或相邻目录",
    )
    args = parser.parse_args()
    if args.project_id and (not args.config or args.category):
        parser.error("按项目 ID 创建时必须提供 --config，不能同时提供 --category")
    if args.config and not args.project_id:
        parser.error("--config 必须配合 --project-id 使用")
    project_name = (args.project_name or "").strip()
    project_id = (args.project_id or "").strip()
    if args.project_name is not None and not project_name:
        parser.error("项目名称不能为空")
    if args.project_id is not None and not project_id:
        parser.error("项目 ID 不能为空")
    if args.category is not None and not args.category.strip():
        parser.error("需求分类不能为空")
    if args.sprint is not None and not args.sprint.strip():
        parser.error("迭代名称不能为空")
    if args.proposer is not None and not args.proposer.strip():
        parser.error("提出人不能为空")
    if args.product_manager is not None and not args.product_manager.strip():
        parser.error("产品经理不能为空")
    items, config = load_input(args.document, args.config, args.title)
    targets: dict[str, dict[str, str]] = {}
    for item in items:
        title = normalize(item["title"])
        row_project = normalize(item.get("project_name"))
        row_category = normalize(item.get("category"))
        row_sprint = normalize(item.get("sprint_name") or args.sprint)
        if project_id:
            if row_project or row_category:
                parser.error("表格指定项目或分类时请使用名称模式，不能配合 --project-id")
            targets[title] = {"project_id": project_id, "sprint_name": row_sprint}
        else:
            target_project = row_project or project_name
            target_category = row_category or normalize(args.category)
            if not target_project or not target_category:
                parser.error(f"需求“{title}”缺少项目名称或需求分类")
            targets[title] = {"project_name": target_project, "category": target_category, "sprint_name": row_sprint}
    emit("plan", mode="apply" if args.apply else "preview", project_name=project_name or None,
         project_id=project_id or None, category=args.category,
         requirements=[{"title": x["title"], "tasks": x["subtasks"], "acceptance": x.get("acceptance", ""),
                        **targets[normalize(x["title"])],
                        "proposer": x.get("proposer") or args.proposer or "项目默认规则",
                        "product_manager": x.get("product_manager") or args.product_manager or "项目默认规则"} for x in items],
         proposer=args.proposer or "执行时使用项目默认规则", product_manager=args.product_manager or "执行时使用项目默认规则",
         custom_field_ids=[f["_customfieldId"] for f in config.get("custom_fields", [])])
    if not args.apply:
        return 0
    logging.disable(logging.CRITICAL)
    server = load_mcp_server(args.mcp_skill_dir)
    server._ensure_logged_in()
    client = server._get_client()
    headers = {"Content-Type": "application/json", "X-Tenant-Id": server.ORG_ID}
    projects: dict[str, str] = {}
    configurations: dict[tuple[str, str], dict] = {}
    sprints: dict[tuple[str, str], str] = {}
    groups: dict[str, dict] = {}
    user = server._logged_in_user or {}
    for item in items:
        title = normalize(item["title"])
        target = targets[title]
        if project_id:
            current_id, current_config = project_id, dict(config)
        else:
            name, category = target["project_name"], target["category"]
            if name not in projects:
                projects[name] = resolve_project(client, server.ORG_ID, name, headers)
            current_id = projects[name]
            key = (current_id, category)
            if key not in configurations:
                configurations[key] = resolve_project_config(client, server.ORG_ID, current_id, category, str(user.get("_id") or ""))
            current_config = dict(configurations[key])
        if target.get("sprint_name"):
            key = (current_id, target["sprint_name"])
            if key not in sprints:
                sprints[key] = resolve_sprint(client, current_id, target["sprint_name"], headers)
            current_config["sprint_id"] = sprints[key]
        current_config = resolve_people_fields(
            client, server, current_id, current_config,
            item.get("proposer") or args.proposer, item.get("product_manager") or args.product_manager,
        )
        group = groups.setdefault(current_id, {"items": [], "configs": {}})
        group["items"].append(item)
        group["configs"][title] = current_config
    emit("people_fields_resolved", fields=["提出人", "产品经理"])
    # Resolve and preflight every requested project before making any remote write.
    for current_id, group in groups.items():
        preflight(client, server.ORG_ID, current_id, group["items"], {}, group["configs"])
    for current_id, group in groups.items():
        execute(client, server.ORG_ID, current_id, group["items"], {}, group["configs"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
