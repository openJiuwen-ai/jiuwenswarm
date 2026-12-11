"""Native PPT RSI adapter using Relay's existing Skill and capability-bound host."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import posixpath
import re
import shutil
import time
import logging
import zipfile
from xml.etree import ElementTree
from pathlib import Path
from uuid import uuid4
from contextlib import asynccontextmanager

from openjiuwen.rsi.artifact_rsi.ppt_opt.backend import (
    ArtifactEvidence, CandidateArtifact, RevisionResult,
)
from jiuwenswarm.server.rsi.relay_ppt_host import RelayPptConnection

logger = logging.getLogger(__name__)


def make_ppt_backend(name: str | None):
    if not name or name == "html":
        return None
    if name != "relay_native":
        raise ValueError("ppt_backend 必须是 html 或 relay_native")
    return RelayPptBackend(RelayPptConnection.load())


def deck_pages(path: Path) -> list[str]:
    try:
        return _deck_pages(path)
    except (OSError, KeyError, zipfile.BadZipFile, ElementTree.ParseError) as error:
        raise ValueError("候选 PPTX 缺失或结构不完整，请完成原生保存") from error


def _deck_pages(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None or "ppt/presentation.xml" not in archive.namelist():
            raise ValueError("原生 PPTX 文件无效")
        ns = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
              "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
        relationships = ElementTree.fromstring(archive.read("ppt/_rels/presentation.xml.rels"))
        targets = {item.attrib["Id"]: posixpath.normpath("ppt/" + item.attrib["Target"])
                   for item in relationships if item.attrib.get("TargetMode") != "External"}
        tree = ElementTree.fromstring(archive.read("ppt/presentation.xml"))
        pages = [targets[item.attrib["{" + ns["r"] + "}id"]] for item in tree.findall("p:sldIdLst/p:sldId", ns)]
        if not pages:
            raise ValueError("原生 PPTX 缺少页面")
        def page_hash(name):
            parts = {}
            def collect(part):
                if part in parts:
                    return
                parts[part] = hashlib.sha256(archive.read(part)).hexdigest()
                relation = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
                if relation not in archive.namelist():
                    return
                parts[relation] = hashlib.sha256(archive.read(relation)).hexdigest()
                for item in ElementTree.fromstring(archive.read(relation)):
                    if item.attrib.get("TargetMode") == "External":
                        continue
                    target = item.attrib["Target"]
                    target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.dirname(part) + "/" + target)
                    collect(target)
            collect(name)
            return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()
        return [page_hash(name) for name in pages]


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _deck_order(path):
    with zipfile.ZipFile(path) as archive:
        tree = ElementTree.fromstring(archive.read("ppt/presentation.xml"))
        return [dict(item.attrib) for item in tree.findall(
            "{http://schemas.openxmlformats.org/presentationml/2006/main}sldIdLst/"
            "{http://schemas.openxmlformats.org/presentationml/2006/main}sldId")]


def _skill_identity(root):
    digest = hashlib.sha256()
    for directory, children, files in os.walk(root):
        children[:] = sorted(name for name in children if name not in {
            "node_modules", ".git", ".venv", "__pycache__", "evolution", "output", ".cache",
        })
        for filename in sorted(files):
            path = Path(directory) / filename
            if path.suffix.lower() not in {".md", ".mjs", ".js", ".json", ".txt", ".pptx", ".wasm"}:
                continue
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(_digest(path).encode())
    return "relay-native-v1:" + digest.hexdigest()


def _operation(environment):
    from openjiuwen.core.sys_operation import SysOperation, SysOperationCard, OperationMode

    class ShellEnvironment:
        def __init__(self, shell):
            self.shell = shell

        def __getattr__(self, name):
            method = getattr(self.shell, name)
            if name not in {"execute_cmd", "execute_cmd_stream", "execute_cmd_background"}:
                return method

            def invoke(*args, **kwargs):
                kwargs["environment"] = {**environment, **(kwargs.get("environment") or {})}
                return method(*args, **kwargs)
            return invoke

    class TaskOperation(SysOperation):
        def shell(self):
            return ShellEnvironment(super().shell())

    return TaskOperation(SysOperationCard(id="relay-ppt-" + uuid4().hex, mode=OperationMode.LOCAL))


class RelayPptBackend:
    name = "relay_native"

    def __init__(self, connection: RelayPptConnection):
        self.connection = connection
        self.identity = _skill_identity(connection.skill_dir) + ":" + connection.host_build_id

    @asynccontextmanager
    async def _session(self, workspace, status_root=None):
        from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state import write_json
        status = Path(status_root or workspace) / "native_host_state.json"
        write_json(status, {"status": "connecting"})
        try:
            async with self.connection.session(workspace) as session:
                write_json(status, {"status": "connected"})
                yield session
        except BaseException as error:
            write_json(status, {"status": "failed"})
            leaf = error
            while len(getattr(leaf, "exceptions", ())) == 1:
                leaf = leaf.exceptions[0]
            if isinstance(leaf, ValueError) and leaf is not error:
                raise ValueError(str(leaf)) from error
            raise
        else:
            write_json(status, {"status": "idle"})

    async def _agent(self, session, workspace, model):
        from openjiuwen.harness.rails import SkillUseRail, SysOperationRail
        from openjiuwen.rsi.artifact_rsi.ppt_opt.assembly import assemble_ppt_agent
        from jiuwenswarm.server.rsi.ppt_runtime import _web_tools, _vision_and_mcp, _vision_tools

        vision, _ = _vision_and_mcp()
        tools = _web_tools() + (_vision_tools(vision) if vision is not None else [])
        return assemble_ppt_agent(
            name="relay_ppt", description="Use Relay's original native PPT Skill.",
            system_prompt=("你执行 PPT RSI 的原生产物任务。必须读取并使用 pptx-craft Skill。"
                           "只用当前 pptx-mcp 编辑文稿；已确认的 brief/大纲/内容是输入，不重复审批。"
                           "保留 Skill 全部路由和质量检查。禁止输出 HTML 替代 PPTX。"
                           "子 Agent 可以分析和准备素材；只有主 Agent 写入当前文档，禁止并发编辑同一文稿。"
                           "所有编辑必须在任务副本上进行，必须显式保存。"),
            workspace=workspace, model=model, max_iterations=100, tools=tools,
            mcps=[session.config], vision_model_config=vision,
            sys_operation=_operation(self.connection.environment()),
            enable_subagent_runtime=True, add_general_purpose_agent=True,
            rails=[SysOperationRail(), SkillUseRail(
                skills_dir=str(self.connection.skill_dir.parent),
                enabled_skills=[self.connection.skill_dir.name],
                skill_mode=SkillUseRail.SKILL_MODE_AUTO_LIST, include_tools=False,
            )], restrict_to_work_dir=False,
        )

    async def generate(self, request):
        confirmed_roles = getattr(request.brief, "reference_choices", {})
        template = None
        if any(role in {"style", "content_and_style"} for role in confirmed_roles.values()):
            # The brief adds the confirmed PPT before any legacy templates.
            template = request.brief.templates[0]
        return await self._execute(request.workspace, request.model, request.request_id,
                                   "生成整本 PPT。", None, None, template_pptx=template)

    async def _prepare_copy(self, source, target, request_id):
        cli = self.connection.skill_dir / "packages" / "cli" / "dist" / "cli.js"
        target.parent.mkdir(parents=True, exist_ok=True)
        process = await asyncio.create_subprocess_exec(
            str(self.connection.node_path), str(cli), "prepare-pptx-copy", "--source", str(source),
            "--output", str(target), "--request-id", request_id,
            env={**os.environ, **self.connection.environment()},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=60)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            if process.returncode is None:
                process.kill()
                await process.wait()
            raise
        if process.returncode:
            raise ValueError("Relay 准备候选副本失败：" + stderr.decode(errors="replace")[-1500:])
        if _digest(source) != _digest(target):
            raise ValueError("原生副本与源版本不一致")

    async def revise(self, request):
        candidate, plan = await self._execute(
            request.workspace, request.model, "flow-modify-" + request.review_dir.name,
            "根据 Issue List 和评估报告制定 Edit Plan 并修改本轮副本。",
            request.pptx, request,
        )
        return RevisionResult(plan, candidate)

    async def _execute(self, root, model, request_id, instruction, baseline, revision, *, template_pptx=None):
        from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.format_repair import invoke_until_valid, file_text
        from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.references import edit_target_slides
        from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state import write_json
        from openjiuwen.rsi.artifact_rsi.ppt_opt.schema.brief import load_saved_brief
        from openjiuwen.rsi.artifact_rsi.ppt_opt.schema.report import OptimizerEditPlan

        root = Path(root).resolve()
        inputs = "".join(_digest(root / name) for name in ("brief.json", "outline.json", "content.json") if (root / name).is_file())
        key = hashlib.sha256((request_id + (str(_digest(baseline)) if baseline else "") + inputs + self.identity).encode()).hexdigest()
        journal = root / "native_requests" / (key + ".json")
        if journal.is_file():
            record = json.loads(journal.read_text(encoding="utf-8"))
            saved_path = Path(record["pptx"]).resolve(strict=True)
            saved_path.relative_to(root / "attempts")
            if _digest(saved_path) != record["sha256"]:
                raise ValueError("已保存的原生候选发生变化，拒绝重复应用修改")
            candidate = CandidateArtifact(saved_path, request_id, record["summary"], record["modified_slides"], record["metadata"])
            plan = OptimizerEditPlan.model_validate(record["plan"]) if record.get("plan") else None
            return (candidate, plan) if revision else candidate
        attempt = root / "attempts" / uuid4().hex
        attempt.mkdir(parents=True)
        output = attempt / "deck.pptx"
        plan_path = attempt / "edit_plan.json"
        before = deck_pages(baseline) if baseline else None
        before_order = _deck_order(baseline) if baseline else None
        edit_request = ""
        allowed_pages = set()
        if revision:
            brief = load_saved_brief((root / "brief.json").read_text(encoding="utf-8"))
            edit_request = brief.edit_request
            allowed_pages = edit_target_slides(edit_request)
            if not allowed_pages <= set(range(1, len(before) + 1)):
                raise ValueError("指定修改的页码超出原稿范围")
        copy_id = "copy-" + uuid4().hex
        if baseline:
            await self._prepare_copy(baseline, output, copy_id)
        if template_pptx:
            instruction += (
                "按 template_pptx 复用版式并生成新稿。用 Skill 的 resolve-template-route.mjs "
                "把它作为 --source 并执行 fill-direct。页数及每页主题以确认的大纲为准，"
                "正文使用确认的内容卡片，不继承样例正文。"
            )
        query = instruction + "\n" + json.dumps({
            "brief": str(root / "brief.json"), "outline": str(root / "outline.json"),
            "content": str(root / "content.json"), "output_pptx": str(output),
            "output_dir": str(attempt), "copy_request_id": copy_id if baseline else None,
            "task_state": str(root / "task.json"),
            **({"template_pptx": template_pptx} if template_pptx else {}),
        }, ensure_ascii=False)
        if revision:
            query += (f"\nIssue List: {revision.review_dir / 'issue_list.json'}"
                      f"\n评估报告: {revision.review_dir / 'evaluation_report.json'}"
                      f"\n先写 {plan_path}，严格符合 JSON schema："
                      + json.dumps(OptimizerEditPlan.model_json_schema(), ensure_ascii=False)
                      + f"\nbase_artifact_id 必须为 {revision.report.artifact_id}。"
                      "只修改计划涉及页面；不改页序。没有可执行修改时 edits=[]，不要编辑。")
            if edit_request:
                query += (
                    "\n以 Brief 的 edit_request 为本轮修改目标。原稿的页数、页序和非目标页面原样保留。"
                    "可读取 Brief 的 reference_materials 作为内容依据，templates 只用于参考目标页的配色和版式。"
                    "使用已绑定的工作副本文档执行编辑，并保持该文档绑定。"
                    "\n问卷确认的修改要求：" + edit_request
                )
                if allowed_pages:
                    query += f"\n只允许修改以下页码：{sorted(allowed_pages)}。计划中的每条修改必须指向其中一页。"
        query += "\n完成后保持当前文档绑定，执行 save_pptx；交付使用保存回执的 workingPath。"
        async with self._session(root) as session:
            started = time.monotonic()
            if baseline:
                await session.json("open_pptx", {"workingPath": str(output), "requestId": copy_id})
                logger.info("relay PPT candidate open completed in %.3fs", time.monotonic() - started)
            agent = await self._agent(session, attempt / "agent", model)

            async def validate(_):
                plan = OptimizerEditPlan.model_validate_json(file_text(plan_path)) if revision else None
                if plan and plan.base_artifact_id != revision.report.artifact_id:
                    raise ValueError("Edit Plan 基线版本不匹配")
                if plan and allowed_pages and any(edit.target.slide not in allowed_pages for edit in plan.edits):
                    raise ValueError("修改计划超出用户确认的页面范围")
                if plan is not None and not plan.edits:
                    return None, plan
                caps = await session.json("get_native_capabilities", {})
                if not caps.get("features", {}).get("snapshot"):
                    raise ValueError("Relay 宿主没有启用原生 PNG snapshot_slide")
                saving = time.monotonic()
                saved = await session.json("save_pptx", {"expectedRevision": caps["revision"]})
                logger.info("relay PPT save completed in %.3fs", time.monotonic() - saving)
                if saved.get("status") != "saved" or saved.get("dirty") is not False:
                    raise ValueError("PPT 保存未完成")
                path = Path(saved["workingPath"]).resolve()
                if not path.is_file():
                    raise ValueError("宿主保存回执的文件尚不存在，请完成原生保存")
                path.relative_to(attempt)
                pages = deck_pages(path)
                modified = list(range(1, len(pages) + 1))
                if plan is not None:
                    if len(pages) != len(before):
                        raise ValueError("原生修改不允许改变页面数量")
                    if _deck_order(path) != before_order:
                        raise ValueError("原生修改不允许改变页面顺序或身份")
                    modified = [i + 1 for i, (old, new) in enumerate(zip(before, pages)) if old != new]
                    allowed = {edit.target.slide for edit in plan.edits}
                    if None not in allowed and not set(modified) <= allowed:
                        raise ValueError("候选修改了 Edit Plan 范围之外的页面")
                    if edit_request and not modified:
                        raise ValueError("工作副本中没有检测到有效的页面修改")
                    write_json(revision.review_dir / "edit_plan.json", plan.model_dump())
                candidate = CandidateArtifact(path, request_id, "Relay 原生文稿已保存", modified, {
                    "instance_id": self.connection.instance_id, "skill_sha256": _digest(self.connection.skill_dir / "SKILL.md"),
                    "skill_identity": self.identity,
                    "host_build_id": self.connection.host_build_id,
                    "saved_revision": saved["revision"], "sha256": _digest(path),
                })
                return candidate, plan

            try:
                result = await invoke_until_valid(
                    agent=agent, query=query, workspace=root, conversation_id="relay-ppt-" + attempt.name,
                    validate=validate, format_hint="保留正确内容，修复校验错误并完成原生保存。",
                    preview=lambda _: file_text(plan_path),
                )
            finally:
                await agent.aclose()
        if result[0] is not None:
            candidate, plan = result
            write_json(journal, {
                "pptx": str(candidate.pptx), "sha256": _digest(candidate.pptx),
                "summary": candidate.summary, "modified_slides": candidate.modified_slides,
                "metadata": candidate.metadata, "plan": plan.model_dump() if plan else None,
            })
        return result if revision else result[0]

    async def inspect(self, pptx, directory, slide_count):
        from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state import write_json
        path = Path(pptx).resolve(strict=True)
        directory.mkdir(parents=True, exist_ok=True)
        snapshots, errors = [], {}
        digest = _digest(path)
        started = time.monotonic()
        copy_id = "inspect-" + uuid4().hex
        inspection_copy = directory / "input" / (copy_id + ".pptx")
        await self._prepare_copy(path, inspection_copy, copy_id)
        async with self._session(directory, path.parent.parent) as session:
            await session.json("open_pptx", {"workingPath": str(inspection_copy), "requestId": copy_id})
            for index in range(slide_count):
                try:
                    image = await session.call("snapshot_slide", {"slideIndex": index})
                    block = next(item for item in image.content if item.type == "image" and item.mimeType == "image/png")
                    png = base64.b64decode(block.data, validate=True)
                    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                        raise ValueError("宿主没有返回 PNG")
                    state = await session.json("read_slide", {"slideIndex": index, "detail": "state"})
                    native = await session.json("read_rsi_evidence", {"slideIndex": index})
                    audit = native["layoutAudit"]
                    target = directory / f"slide_{index + 1:02d}.png"
                    target.write_bytes(png)
                    objects = [{
                        "object_id": item["id"], "shape_name": item["type"],
                        "object_type": "text_box" if item.get("text") else item["type"],
                        "text_content": item.get("text", ""),
                        "bbox_emu": [round(item[key] * 9525) for key in ("x", "y", "w", "h")],
                        "font_sizes_pt": [item["fontSizePt"]] if item.get("fontSizePt") else [],
                        "has_image": item["type"] == "picture", "image_path": "", "z_order": order,
                    } for order, item in enumerate(native["elements"])]
                    snapshots.append({
                        "slide_id": index + 1, "native_slide_id": state.get("slideId"),
                        "html_sha256": digest, "artifact_sha256": digest,
                        "png_sha256": hashlib.sha256(png).hexdigest(), "png": str(target),
                        "source": str(path), "objects": objects, "title": "", "reading_view": {},
                        "validity": _layout_validity(audit),
                    })
                except (ValueError, StopIteration, OSError, KeyError) as exc:
                    errors[str(index + 1)] = str(exc)
        if _digest(path) != digest:
            raise ValueError("截图期间已保存版本发生变化")
        # Immutable artifact sidecar is also the HTTP-facing preview source.
        evidence = path.with_suffix("") / "native-evidence"
        evidence.mkdir(parents=True, exist_ok=True)
        for snapshot in snapshots:
            source = Path(snapshot["png"])
            target = evidence / source.name
            if source != target:
                shutil.copyfile(source, target)
        write_json(evidence / "manifest.json", {
            "sha256": digest, "slide_count": slide_count, "errors": errors,
            "renderer": "relay-native-v1", "instance_id": self.connection.instance_id,
            "host_build_id": self.connection.host_build_id,
        })
        logger.info("relay PPT inspection completed in %.3fs (%d pages)", time.monotonic() - started, slide_count)
        return ArtifactEvidence(snapshots, errors)


def _layout_validity(audit):
    """Map only measured native checks; never pass absent DOM-only evidence."""
    issues = audit.get("issues", [])
    checks = {
        "overflow": ("out of bounds:", "out-of-bounds"),
        "text_clip": ("text overflow:", "text-overflow"),
        "text_collision": ("overlap",),
        "low_contrast": ("low contrast:",),
    }
    validity = {"native_layout": audit, "available_checks": list(checks)}
    for name, patterns in checks.items():
        findings = [issue for issue in issues if any(pattern in issue.lower() for pattern in patterns)]
        validity[name + "_count"] = len(findings)
        from openjiuwen.rsi.artifact_rsi.ppt_opt.evaluation.probes import SPATIAL_CHECKS
        validity[SPATIAL_CHECKS[name]] = findings
    return validity
