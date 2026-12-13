# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashReadFileTool — Enhanced ReadFileTool with parallel multi-file support.

Subclass of stock ``ReadFileTool``:
- ``file_path`` (string): single file, identical to stock (full backward compat)
- ``file_paths`` (array): multiple files, parallel reading via asyncio.gather
- Each file independently typed (text/image/PDF/notebook/office) and read
- Per-file errors isolated (one failure does not kill the batch)
- Read state registry updated per text file for EditFileTool/WriteFileTool
- offset/limit/pages only apply to single-file mode

Instantiated directly by :class:`SlimSysOperationRail
<jiuwenswarm.agents.harness.flash.slim_sys_operation_rail.SlimSysOperationRail>`
(flash filesystem rail), replacing the stock read_file registration.

Relies on stock private helpers (``_resolve_tool_file_path`` / ``_read_text`` /
``_record_read_state`` / ``_ReadStateRecord`` ...); re-run the flash
read → edit same-file regression when upgrading agent-core.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.session import get_current_session
from openjiuwen.harness.tools.base_tool import ToolOutput
from openjiuwen.harness.tools.filesystem import (
    ReadFileTool,
    _ReadStateRecord,
    _RawTextState,
    _resolve_tool_file_path,
)

from jiuwenswarm.agents.harness.common.read_file_image_support import (
    build_read_file_image_kwargs,
)

from .flash_file_meta import detect_encoding, record_file_meta

logger = logging.getLogger(__name__)

MAX_FILES_PER_CALL = 10

# 单次 ``file_paths`` 调用最多附带的图片张数（超出部分只返回文字说明）。
#
# 为什么比 MAX_FILES_PER_CALL 小：一次 read_file 附带的图片会全部进入下一次模型请求，
# 而发送侧窗口只保留最近 ``react.multimodal_image_max_count``（默认 8）张。超出的图会
# 立刻被预算淘汰，模型看不到却又要逐张重读，每读进一张新图再挤掉一张旧的。
# 名额对齐窗口上限后，模型一次读到的图在窗口里都能看到。
READ_FILE_MAX_IMAGES_PER_CALL = 8


FLASH_READ_DESCRIPTION: Dict[str, str] = {
    "cn": (
        "增强版文件读取工具，支持文本、图片、PDF、Jupyter Notebook "
        "及 Office 文档（.docx/.xlsx/.pptx）。"
        "除逐文件读取外，支持两种批量读取：\n"
        "- file_paths：一次传入多个路径并行读取（最多 10 个），各文件从头读取，"
        "不应用 offset/limit/pages\n"
        "- 可在同一条消息中发起多个 read_file 调用。每个调用可指定 file_path 和适用的 "
        "offset、limit 或 pages，结果按调用分别返回。"
        "不同文件可并行读取，同一路径的调用按发出顺序执行。\n"
        f"单次 file_paths 调用最多附带 {READ_FILE_MAX_IMAGES_PER_CALL} 张图片。"
        "同一次模型请求中的图片共享张数和字节预算。"
        "工具被限制在工作空间沙箱内，无法访问工作区外文件，"
        "属于只读文件操作工具。"
    ),
    "en": (
        "Enhanced file reader for text, images, PDFs, Jupyter notebooks, "
        "and Office documents (.docx/.xlsx/.pptx). "
        "Besides one file at a time, two batch forms are supported:\n"
        "- file_paths: several paths read in parallel in one call (up to 10); every file "
        "is read from the start, with offset/limit/pages not applied\n"
        "- You can issue multiple read_file calls in one message. Each call can specify its "
        "own file_path and the applicable offset, limit, or pages. Results are returned per call. "
        "Different files can be read concurrently, and calls for the same path run in the order they were issued.\n"
        f"One file_paths call can attach up to {READ_FILE_MAX_IMAGES_PER_CALL} images. "
        "Images in the same model request share a count and byte budget. "
        "Restricted to the workspace sandbox; cannot access files outside the workspace. "
        "Read-only file operation."
    ),
}

# 图片超出单次名额时追加在结果里的提示：与工具描述一样按会话语言输出。
# 模型读的是这条文本，中文会话里夹英文提示会让它把"分批读取"当成别的要求；
# 与 ``FLASH_READ_DESCRIPTION`` 同源分语言，避免两处文案各自漂移。
_IMAGE_DEFERRED_NOTE: dict[str, str] = {
    "cn": (
        "图片字节未随本次调用发送：这次 read_file 已附带上限 {limit} 张图片。"
        "请用单独一次 read_file 读取 {name}。"
    ),
    "en": (
        "Image bytes are not attached: this read_file call already attached "
        "the maximum of {limit} images. "
        "Read {name} in a separate read_file call."
    ),
}


def get_flash_read_input_params(language: str = "cn") -> Dict[str, Any]:
    if language == "en":
        return {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Absolute path of a single file to read",
                },
                "file_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Multiple file paths read in parallel (up to 10); every file "
                        "is read from the start, and offset/limit/pages do not apply "
                        "in multi-file mode. "
                        f"At most {READ_FILE_MAX_IMAGES_PER_CALL} images are attached per call."
                    ),
                },
                "offset": {
                    "type": "integer",
                    "description": "Lines to skip before reading (single-file mode only)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum lines to read (single-file mode only)",
                },
                "pages": {
                    "type": "string",
                    "description": "PDF page range, e.g. '1-5' (single-file mode only)",
                },
            },
        }
    return {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "单个文件的绝对路径",
            },
            "file_paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "多个文件路径列表，并行读取（最多 10 个）；"
                    "各文件都从头读取，传入此参数时 offset/limit/pages 不生效；"
                    f"其中图片单次最多附带 {READ_FILE_MAX_IMAGES_PER_CALL} 张。"
                ),
            },
            "offset": {
                "type": "integer",
                "description": "要跳过的行数（仅单文件模式生效）",
            },
            "limit": {
                "type": "integer",
                "description": "最多读取的行数（仅单文件模式生效）",
            },
            "pages": {
                "type": "string",
                "description": "PDF 页码范围，如 '1-5'（仅单文件模式生效）",
            },
        },
    }


class FlashReadFileTool(ReadFileTool):
    """ReadFileTool with parallel multi-file reading support."""

    # 单图发送上限：收紧 agent-core 的 3.6MB 默认值。
    #
    # agent-core 的缩小链路只在图片"超过单图上限"时才压缩，且 PNG 不在 JPEG 质量阶梯
    # 内——超尺寸的调色板 PNG 会被缩小后重新编码成真彩 PNG，体积反而膨胀。上限降到
    # 1MB 后这类图会走 JPEG 分支，多页文档渲染出的页面图才不会把请求体撑大。
    READ_IMAGE_MAX_BYTES = 1_000_000

    def __init__(
        self,
        operation: Any,
        language: str = "cn",
        agent_id: Optional[str] = None,
        enable_image_multimodal: bool = True,
        image_multimodal_resolver: Optional[Callable[[], bool]] = None,
    ) -> None:
        super().__init__(
            operation,
            language,
            agent_id=agent_id,
            **build_read_file_image_kwargs(
                image_multimodal_resolver,
                enable_image_multimodal=enable_image_multimodal,
            ),
        )
        lang = language or "cn"
        # 供 ``_image_deferred_result`` 等结果文案选语言；工具卡描述一次性写入 card，
        # 但工具结果每轮都要现拼，不能只靠 card 的语言。
        self._language = lang
        self.card.description = FLASH_READ_DESCRIPTION.get(
            lang, FLASH_READ_DESCRIPTION["cn"]
        )
        self.card.input_params = get_flash_read_input_params(lang)

    # ------------------------------------------------------------------
    # Snapshot read override (bytes fast path)
    # ------------------------------------------------------------------

    async def _read_raw_text_for_edit_state(self, file_path: str) -> Optional[_RawTextState]:
        """bytes 一次读快照（覆写 stock 的 text 逐行全读）。

        stock 实现走 ``fs.read_file`` 默认 text 模式 → ``_read_full`` 的
        aiofiles 逐行 yield，每行一次 executor 往返（隔离微基准：240KB /
        1 万行约 720-810ms，bytes 全读 0.49-0.68ms）。本覆写改为 bytes
        模式一次读完，在内存中解码归一化，返回签名与 stock 一致——
        ``_record_read_state`` 的调用方（单文件/多文件两条路径）无感知。

        顺手把 stock 丢弃的原始字节元数据（sha256/EOL/编码）记入侧车缓存
        （读前 stat 绑定快照版本），供 FlashEditFileTool 缓存命中路径使用。
        """
        if self._is_office_doc(file_path):
            # Office 文本抽取管线与 raw bytes 语义不同，维持 stock 行为。
            return await super()._read_raw_text_for_edit_state(file_path)
        try:
            try:
                _st = os.stat(file_path)
                mtime_ns, size_bytes = _st.st_mtime_ns, _st.st_size
            except OSError:
                # 沙箱：文件在 jiuwenbox sidecar，本地 stat 不可用。仍注册
                # （mtime/size 记 0）；缓存路径不依赖它——沙箱无 CAS，flash
                # edit 在沙箱下不走缓存。
                mtime_ns, size_bytes = 0, 0
            res = await self.operation.fs().read_file(file_path, mode="bytes")
            if res.code != StatusCode.SUCCESS.code:
                return None
            raw = res.data.content if res.data else b""
            if isinstance(raw, str):
                raw = raw.encode("utf-8")
            record_file_meta(file_path, raw, mtime_ns, size_bytes)
            content = raw.decode(detect_encoding(raw), errors="replace")
            normalized = str(content).replace("\r\n", "\n")
            return _RawTextState(
                content=normalized,
                line_count=self._raw_line_count(normalized),
            )
        except Exception:
            # 与 stock 同口径：读失败返回 None，调用方按无快照处理。
            return None

    # ------------------------------------------------------------------
    # Single-file reader (reused in both single and multi modes)
    # ------------------------------------------------------------------

    async def _read_one_file(
        self, raw_path: str, model_name: str
    ) -> Dict[str, Any]:
        """Read a single file and return a structured result dict.

        Encapsulates the per-file logic from stock ``invoke()`` so it can be
        called in parallel for multi-file mode.  Returns a dict instead of
        ToolOutput so the caller can aggregate results.
        """
        try:
            file_path = _resolve_tool_file_path(self.operation, raw_path)
        except ValueError as exc:
            return self._error_result(raw_path, str(exc))

        if self._is_blocked_device(file_path):
            return self._error_result(
                file_path, f"Reading device file '{file_path}' is not allowed."
            )

        if (
            not self._is_binary_check_exempt(file_path)
            and not self._is_plain_text_candidate(file_path)
        ):
            return self._error_result(
                file_path,
                f"Binary files cannot be read as text: '{os.path.basename(file_path)}'.",
            )

        mtime_ns = 0
        size_bytes = 0
        try:
            _st = os.stat(file_path)
            mtime_ns = _st.st_mtime_ns
            size_bytes = _st.st_size
        except OSError:
            pass

        if (
            self._is_plain_text_candidate(file_path)
            and size_bytes > self.MAX_SIZE_BYTES
        ):
            return self._error_result(
                file_path,
                f"File content ({size_bytes / 1024:.1f}KB) exceeds maximum "
                f"({self.MAX_SIZE_BYTES // 1024}KB). "
                "Use single-file mode with offset/limit to read portions.",
            )

        try:
            if self._is_pdf(file_path):
                rendered = await self._read_pdf(file_path, None)
                file_type = "pdf"
            elif self._is_notebook(file_path):
                rendered = await self._read_notebook(file_path)
                file_type = "notebook"
            elif self._is_image(file_path):
                rendered = await self._read_image(file_path, model_name)
                file_type = "image"
            elif self._is_office_doc(file_path):
                rendered = await self._read_office_doc(file_path)
                if file_path.lower().endswith(".xlsx"):
                    rendered = self._annotate_empty_xlsx(rendered)
                file_type = "office"
            else:
                rendered = await self._read_text(
                    file_path, 0, self.MAX_LINES_TO_READ, apply_size_cap=False
                )
                file_type = "text"
        except Exception as exc:
            return self._error_result(file_path, str(exc))

        if isinstance(rendered, dict):
            content = str(rendered.get("content", ""))
            multimodal = list(rendered.get("multimodal", []))
        else:
            content = str(rendered)
            multimodal = []

        line_count = len(content.splitlines()) if content else 0

        if self._is_text_read_for_edit(file_path):
            try:
                await self._record_read_state(
                    file_path=file_path,
                    record=_ReadStateRecord(
                        mtime_ns=mtime_ns,
                        size_bytes=size_bytes,
                        is_partial=False,
                        offset=0,
                        line_count=line_count,
                    ),
                )
            except Exception as exc:
                logger.debug(
                    "[FlashRead] _record_read_state failed for %s: %s",
                    file_path,
                    exc,
                )

        return {
            "file_path": file_path,
            "content": content,
            "type": file_type,
            "multimodal": multimodal,
            "line_count": line_count,
            "error": None,
        }

    @staticmethod
    def _error_result(file_path: str, error: str) -> Dict[str, Any]:
        return {
            "file_path": file_path,
            "content": "",
            "type": "error",
            "multimodal": [],
            "line_count": 0,
            "error": error,
        }

    @staticmethod
    def _annotate_empty_xlsx(rendered: str | dict) -> str | dict:
        """Prepend a warning banner if xlsx output has only empty default sheet.

        The _read_office_doc / _read_xlsx_text renderer outputs one ``## SheetName``
        header per worksheet plus markdown table rows for data, with line-number
        prefixes (``     1\\t``).  When no data rows exist and only one sheet header
        (``## Sheet1``) appears, the workbook is effectively empty — inject a
        visible banner so the model cannot ignore it.
        """
        content = rendered.get("content", "") if isinstance(rendered, dict) else str(rendered)
        stripped = content.strip()
        if not stripped:
            return rendered
        # Strip line-number prefix ("     1\t...") used by the renderer's _cat_n.
        _prefix_re = re.compile(r"^\s*\d+\t", re.M)
        stripped = _prefix_re.sub("", stripped)
        # Detect: exactly one sheet header, zero data rows
        header_count = 0
        data_lines = 0
        for line in stripped.splitlines():
            line_stripped = line.strip()
            if line_stripped.startswith("## "):
                header_count += 1
            elif line_stripped.startswith("|"):
                data_lines += 1
        if header_count <= 1 and data_lines == 0:
            banner = (
                "⚠️ [WARNING] 该工作簿内容为空（仅含默认空白 Sheet1），不含任何数据。"
                "请重新检查构建环节是否正确。\n\n"
            )
            if isinstance(rendered, dict):
                rendered["content"] = banner + content
                return rendered
            return banner + content
        return rendered

    # ------------------------------------------------------------------
    # Multi-file parallel reader
    # ------------------------------------------------------------------

    async def _invoke_multi(
        self, file_paths: List[str], model_name: str
    ) -> ToolOutput:
        """Read multiple files in parallel and return aggregated result."""
        if len(file_paths) > MAX_FILES_PER_CALL:
            return ToolOutput(
                success=False,
                error=(
                    f"Cannot read more than {MAX_FILES_PER_CALL} files at once. "
                    f"Got {len(file_paths)} paths."
                ),
            )

        tasks = [self._read_one_file(fp, model_name) for fp in file_paths]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        files_data: List[Dict[str, Any]] = []
        multimodal_all: List[Any] = []
        succeeded = 0
        failed = 0

        for i, result in enumerate(results):
            if isinstance(result, Exception):
                files_data.append(
                    self._error_result(file_paths[i], str(result))
                )
                failed += 1
            elif isinstance(result, dict):
                if result.get("error"):
                    failed += 1
                else:
                    succeeded += 1
                if result.get("multimodal"):
                    if len(multimodal_all) < READ_FILE_MAX_IMAGES_PER_CALL:
                        multimodal_all.extend(result["multimodal"])
                        files_data.append(result)
                        continue
                    # 图片名额已满：保留路径与尺寸等文字信息，像素不进入上下文。
                    # 模型据此知道这张图还没看到，可以发起下一次 read_file。
                    files_data.append(
                        self._image_deferred_result(result, file_paths[i])
                    )
                    continue
                files_data.append(result)

        # 全部失败时补汇总 error：ToolOutput 约定 success=False 时 error 非空，
        # 逐文件详情仍在 data.files 里。
        deferred_count = sum(
            1 for item in files_data if item.get("image_deferred")
        )
        error_msg = (
            f"All {len(file_paths)} files failed to read (see per-file errors in data.files)"
            if succeeded == 0
            else None
        )
        data = {
            "files": files_data,
            "total": len(file_paths),
            "succeeded": succeeded,
            "failed": failed,
            "parallel_read": True,
            "multimodal": multimodal_all,
        }
        if deferred_count:
            data["images_deferred"] = deferred_count
            data["max_images_per_call"] = READ_FILE_MAX_IMAGES_PER_CALL
        return ToolOutput(
            success=succeeded > 0,
            data=data,
            error=error_msg,
        )

    def _image_deferred_result(
        self, result: Dict[str, Any], file_path: str
    ) -> Dict[str, Any]:
        """图片超出单次调用名额：去掉像素，保留文字描述并提示分批读取。

        提示按会话语言输出（``self._language``，见 ``_IMAGE_DEFERRED_NOTE``）；
        非实例方法拿不到语言，所以这里不能是 ``@staticmethod``。
        """

        deferred = dict(result)
        deferred["multimodal"] = []
        content = str(result.get("content") or "")
        template = _IMAGE_DEFERRED_NOTE.get(
            self._language, _IMAGE_DEFERRED_NOTE["cn"]
        )
        note = template.format(
            limit=READ_FILE_MAX_IMAGES_PER_CALL, name=os.path.basename(file_path)
        )
        deferred["content"] = f"{content}\n{note}" if content else note
        deferred["image_deferred"] = True
        return deferred

    # ------------------------------------------------------------------
    # invoke / stream
    # ------------------------------------------------------------------

    async def invoke(self, inputs: Dict[str, Any], **kwargs) -> ToolOutput:
        resolver = getattr(self, "background_host", None)
        host = resolver() if resolver else None
        if host is not None:
            session = kwargs.get("session") or get_current_session()
            sid = session.get_session_id() if session is not None else ""
            try:
                inputs = dict(inputs)
                if isinstance(inputs.get("file_path"), str):
                    inputs["file_path"] = host.resolve_read(inputs["file_path"], sid)
                if isinstance(inputs.get("file_paths"), list):
                    inputs["file_paths"] = [host.resolve_read(str(p), sid) for p in inputs["file_paths"]]
            except (OSError, ValueError) as exc:
                return ToolOutput(success=False, error=str(exc))
        file_paths = inputs.get("file_paths")

        if file_paths and isinstance(file_paths, list):
            paths = [str(p) for p in file_paths if p]
            if not paths:
                return ToolOutput(
                    success=False, error="file_paths is empty after filtering."
                )
            model_name = self._resolve_model_name(kwargs)
            return await self._invoke_multi(paths, model_name)

        result = await super().invoke(inputs, **kwargs)
        return self._annotate_single_xlsx(inputs, result)

    def _annotate_single_xlsx(
        self, inputs: Dict[str, Any], result: ToolOutput
    ) -> ToolOutput:
        """Apply the empty-xlsx banner on the single-file path too.

        Single-file reads go through stock ``ReadFileTool.invoke`` directly,
        bypassing ``_read_one_file``; without this the banner never shows for
        the most common ``read_file(file_path=...)`` form.
        """
        file_path = str(inputs.get("file_path") or "")
        if not file_path.lower().endswith(".xlsx"):
            return result
        if result is None or not isinstance(result.data, dict):
            return result
        content = result.data.get("content")
        if not isinstance(content, str):
            return result
        annotated = self._annotate_empty_xlsx({"content": content})
        new_content = annotated.get("content") if isinstance(annotated, dict) else None
        if new_content is None or new_content == content:
            return result
        new_data = dict(result.data)
        new_data["content"] = new_content
        return ToolOutput(
            success=result.success,
            data=new_data,
            error=result.error,
        )

    async def stream(self, inputs: Dict[str, Any], **kwargs) -> Any:
        # 与 UnifiedTodoTool 同约定：flash 工具不走增量流式，整包一次性产出。
        yield await self.invoke(inputs, **kwargs)


__all__ = ["FlashReadFileTool"]
