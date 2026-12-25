"""Region writes and new pages: ``clouddoc_write_region`` and ``clouddoc_add_page``."""

from __future__ import annotations

import re

from jiuwenswarm.clouddoc.providers.base import (
    PageAdded,
    ProviderError,
)
from jiuwenswarm.clouddoc.tools.base import ToolkitBase
from jiuwenswarm.clouddoc.tools.cards import (
    Tool,
)
from jiuwenswarm.clouddoc.tools.common import (
    DOC_ID_PARAM,
    _fail,
    _named_in,
    _ok,
    _write_refusal,
    make_tool,
)

# A cell range in A1 form, with or without a sheet: ``Sheet1!A1:B2``, ``'Q3 data'!C4``.
_A1 = re.compile(r"^(?:(?P<sheet>'(?:[^']|'')+'|[^!]+)!)?(?P<c1>[A-Z]+)(?P<r1>\d+)"
                 r"(?::(?P<c2>[A-Z]+)(?P<r2>\d+))?$")

# Total size of one write_region call, an empty cell counting as one: the person approves
# each call, and what they approve has to be something they can read.
_MAX_REGION_CHARS = 20000


def _col(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def _rect(address: str) -> tuple[str, int, int, int, int] | None:
    """(sheet, top, left, bottom, right) of an A1 range, or None if it is not one."""
    m = _A1.match(address.strip())
    if not m:
        return None
    sheet = (m["sheet"] or "").strip("'").replace("''", "'").casefold()
    r1, c1 = int(m["r1"]), _col(m["c1"])
    r2, c2 = int(m["r2"] or r1), _col(m["c2"] or m["c1"])
    return sheet, min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2)


def _cells(rows: list[list[str]]) -> list[str]:
    return [cell for row in rows for cell in row]


def _meets(r: tuple | None, q: tuple | None) -> bool:
    if r is None or q is None:
        return False
    rows, cols = r[1] <= q[3] and q[1] <= r[3], r[2] <= q[4] and q[2] <= r[4]
    return r[0] == q[0] and rows and cols


def _overlapping(addresses: list[str]) -> str | None:
    """The first address that overlaps an earlier one in the same call, if any."""
    seen: list[tuple[str, tuple | None]] = []
    for a in addresses:
        r = _rect(a)
        for b, q in seen:
            if a == b or _meets(r, q):
                return a
        seen.append((a, r))
    return None


class RegionTools(ToolkitBase):

    async def add_page(self, doc_id: str | None = None, title: str | None = None) -> dict:
        """Add a worksheet to a spreadsheet, or a slide to a deck, and answer its address.

        **Chat only:** a comment authorizes the passage it marks, and a page that does
        not exist yet is outside every passage. Without this tool a model asked for a
        new sheet makes it with the platform's own CLI, with no receipt anywhere.

        The returned ``at`` is read from the platform's reply, never echoed from the
        request: a platform that renames a duplicate would otherwise hand back an
        address pointing at someone else's page.
        """
        if self._turn_doc_id() is not None:
            return _fail(
                "无人值守回合不提供新增页：批注授权的是它圈中的那段内容，"
                "而尚不存在的页不在任何批注范围内。"
            )
        canonical, err = await self._resolve(doc_id)
        if err:
            return err
        if self._mandate and canonical not in self._read_docs:
            return _fail(
                "本会话尚未读过这篇文档。请先 clouddoc_read 确认是哪篇、现有哪些页，再新增。"
            )
        # The receipt floor of batch_edit and write_region.
        if self._mandate and getattr(self._provider, "receipt_sink", None) is None and not self._ask_channel():
            return _fail(
                "回执通道不可用，这次新增页将没有回执记录（降为不可逆写），而当前会话是 "
                "Full Access——没有确认通道，按底线拒绝。请修复工作区 config 目录的"
                "回执存储，或把会话权限切回逐项确认（default）。"
            )
        refused = await self._pending_summons_refusal(canonical)
        if refused:
            return refused
        want = str(title or "").strip()
        try:
            kind = await self._provider.doc_kind(canonical)
        except ProviderError:
            kind = ""
        if kind == "spreadsheet" and not want:
            return _fail("新增工作表需要 title：工作表名就是之后写入用的区域地址。")
        self._provider.receipt_meta = {
            "source": "add_page",
            "executor": self._executor_label,
            "for_comment_ids_by_old": {},
        }
        try:
            added = await self._provider.add_page(canonical, want)
        except ProviderError as exc:
            return _write_refusal(exc)
        finally:
            self._provider.receipt_meta = None
        address = added.address if isinstance(added, PageAdded) else str(added or "")
        receipt_id = added.receipt_id if isinstance(added, PageAdded) else None
        if not address or address == "None":
            return _fail(
                "平台已执行新增，但没有返回新页的地址。不要重试：先 clouddoc_read 看看新页是否已在，"
                "再告诉用户。",
                status="unknown",
            )
        if kind == "spreadsheet":
            note = (f"已新增，区域地址前缀是 {address!r}；"
                    f"写入内容请用 clouddoc_write_region，例如 at=\"{address}!A1\"。")
        elif kind == "presentation":
            # Google's create call takes no title: said so the caller does not report
            # a title it never wrote.
            owner = getattr(self._provider, "owner", None)  # a router answers per document
            empty_title = getattr(owner(canonical) if callable(owner) else self._provider,
                                  "kind", "") != "feishu"
            empty = ("这一页的标题框和正文框还没有内容（Google 不接受新页标题参数），"
                     if empty_title else "")
            note = f"已新增，页面 id 是 {address!r}；{empty}写入前请先 clouddoc_read 取回它的区域地址。"
        else:
            note = (f"已新增，地址是 {address!r}；"
                    "写入前请先 clouddoc_read 确认新页的区域地址。")
        return _ok(doc_id=canonical, at=address, kind=kind, receipt_id=receipt_id, note=note)

    async def write_region(
        self,
        doc_id: str | None = None,
        at: str | None = None,
        values: list[list[str]] | None = None,
        regions: list[dict] | None = None,
    ) -> dict:
        """State what one or more addressed regions should read like, rather than what to replace.

        The chat path's structural write: moving, swapping, clearing and reordering
        are not replacements ``batch_edit`` can locate, but "A7:B7 should now read
        大家好, empty" says each as one atomic write.

        **Chat only.** The unattended path's authorisation is the region a comment
        anchors to, and a Google spreadsheet comment yields none, so this wider write
        stays where a person approves each call.
        """
        if self._turn_doc_id() is not None:
            return _fail(
                "无人值守回合不提供区域写入：该路径的授权边界是评论锚定的范围，"
                "而表格评论能否给出区域尚未确定。请用 clouddoc_apply_for_comment。"
            )
        canonical, err = await self._resolve(doc_id)
        if err:
            return err
        if self._mandate and canonical not in self._read_docs:
            return _fail(
                "本会话尚未读过这篇文档。共享文档随时可能被他人修改，"
                "请先 clouddoc_read 拿到当前内容与区域坐标再写入。"
            )
        # The receipt floor of batch_edit.
        if self._mandate and getattr(self._provider, "receipt_sink", None) is None and not self._ask_channel():
            return _fail(
                "回执通道不可用，这次区域写入将没有回执记录（降为不可逆写），而当前会话是 "
                "Full Access——没有确认通道，按底线拒绝。请修复工作区 config 目录的"
                "回执存储，或把会话权限切回逐项确认（default）。"
            )
        # ``at``/``values`` is the one-region case of ``regions``; both at once is
        # ambiguous, so it is refused rather than one of them dropped.
        if regions and (at or values):
            return _fail("regions 与 at/values 只能二选一。")
        if regions:
            if not isinstance(regions, list):
                return _fail("regions 必须是数组，每项形如 {\"at\": ..., \"values\": [[...]]}。")
            raw = []
            for i, item in enumerate(regions):
                if not isinstance(item, dict):
                    return _fail(f"regions[{i}] 必须是对象。")
                raw.append((f"regions[{i}]", item.get("at"), item.get("values")))
        elif at:
            raw = [("at", at, values)]
        else:
            return _fail("需要 regions，或者 at 与 values；应为区域地址，如 Sheet1!A7:B7。")
        pairs: list[tuple[str, list[list[str]]]] = []
        for label, a, v in raw:
            if not isinstance(a, str) or not a.strip():
                return _fail(f"{label} 的地址不能为空。")
            if not isinstance(v, list) or not all(isinstance(r, list) for r in v):
                return _fail(f"{label} 的 values 必须是二维数组，如 [[\"大家好\", \"\"]]。")
            if any(isinstance(x, (list, dict, tuple)) for r in v for x in r):
                return _fail(f"{label} 的 values 每个格子只能是一个值，不能再嵌套数组或对象。")
            pairs.append((a.strip(), [[("" if x is None else str(x)) for x in r] for r in v]))

        try:
            cfg = await self._rail_cfg(canonical)
        except ImportError:
            cfg = None
        if cfg is not None and len(pairs) > cfg.max_edits:
            return _fail(f"一次最多写 {cfg.max_edits} 个区域（本次 {len(pairs)} 个）。请分几次写。")
        size = sum(max(1, len(cell)) for _, rows in pairs for cell in _cells(rows))
        if size > _MAX_REGION_CHARS:
            return _fail(f"一次最多写入 {_MAX_REGION_CHARS} 字符（空格子按 1 计，本次 {size}）。请分几次写，并逐次确认。")
        clash = _overlapping([a for a, _ in pairs])
        if clash:
            return _fail(f"区域 {clash} 与同一批里的另一个区域重叠；每个格子在一次写入里只能出现一次。")

        refused = await self._pending_summons_refusal(canonical)
        if refused:
            return refused
        try:
            snap = await self._provider.read(canonical)
        except ProviderError as exc:
            return _fail(f"读取失败（{exc.kind}）：{exc}")
        bare = [a for a, _ in pairs if "!" not in a]
        if snap.kind == "spreadsheet" and bare:
            # A bare range means "the first sheet" to the platform, which neither the
            # caller nor the receipt can be sure of: a read shows only sheets with data.
            return _fail(f"{bare[0]!r} 没有写工作表名。请写成 工作表名!区域，如 Sheet1!A1。")
        if snap.kind == "presentation":
            # Speaker notes flatten like a text box; they are written only when the
            # person asked for notes.
            notes_at = {g.address for g in (snap.segments or ())
                        if g.address and getattr(g, "role", "") == "notes"}
            hit = [a for a, _ in pairs if a in notes_at]
            said = self._user_text()
            asked_for_notes = any(
                _named_in(k, said) for k in ("备注", "speaker notes", "speaker note")
            )
            if hit and not asked_for_notes:
                return _fail(
                    f"这些地址是**演讲者备注**，不是页面上的文本框：{'、'.join(hit[:5])}"
                    "。用户没有要求写备注，所以没有写入。页面内容要写进文本框；"
                    "这一页若没有文本框，用 clouddoc_add_page 新建一页（自带标题框和正文框）再写。"
                )
        # Receipt metadata, set right before the call so no refusal leaves it behind.
        self._provider.receipt_meta = {
            "source": "write_region",
            "executor": self._executor_label,
            "for_comment_ids_by_old": {},
        }
        try:
            result = await self._provider.write_regions(
                canonical, pairs, required_revision_id=snap.revision_id or "")
        except ProviderError as exc:
            return _write_refusal(exc)
        finally:
            self._provider.receipt_meta = None
        if result.status == "conflict":
            return _fail("文档在读取后被人编辑过，**本次未做任何修改**。请重新读取后再写。", status="conflict")
        if result.status == "unknown":
            return _write_refusal(ProviderError("unknown", result.detail or "no confirmation"))
        if result.status != "applied":
            return _fail(f"未能写入：{result.detail or result.status}", status=result.status)
        return _ok(
            detail=f"已把 {'、'.join(a for a, _ in pairs)} 写成指定内容。",
            regions=[a for a, _ in pairs],
            receipt_id=result.receipt_id,
        )

    def _regions_tools(self) -> list[Tool]:
        return [
            make_tool(
                "clouddoc_write_region",
                "按区域写入（表格等有结构的格式）：声明区域应当变成什么内容，而不是替换某段文字。"
                "移动、交换、清空用它。"
                "**跨区域的移动要在一次调用里写完**：源和目的地不在同一个矩形时，"
                "用 regions 一次给出两块，例如把 B7 挪到 A1——"
                "regions=[{'at':'Sheet1!A1','values':[['大家好']]},"
                "{'at':'Sheet1!B7','values':[['']]}]。"
                "分两次调用会让文档中间态出现两份内容。"
                "同一矩形内的重排用 at/values 即可，如 at='Sheet1!A7:B7'、values=[['大家好','']]。"
                "values 形状须与区域一致；仅聊天路径可用；任一区域含公式格会整批拒绝。",
                {"type": "object", "properties": {
                    "doc_id": DOC_ID_PARAM,
                    "regions": {"type": "array", "description": "多个区域，一次原子写入；跨区域移动用这个",
                                "items": {"type": "object", "properties": {
                                    "at": {"type": "string", "description": "区域地址，A1 记法"},
                                    "values": {"type": "array",
                                               "items": {"type": "array", "items": {"type": "string"}}},
                                }, "required": ["at", "values"]}},
                    "at": {"type": "string", "description": "单区域地址（regions 的简写形式）"},
                    "values": {"type": "array", "description": "二维数组，行优先，形状须与区域一致",
                               "items": {"type": "array", "items": {"type": "string"}}},
                }, "required": ["doc_id"]},
                self.write_region,
                parallel_safe=False,
            ),
            make_tool(
                "clouddoc_add_page",
                "给已有表格新增工作表，或给已有幻灯片新增一页。"
                "**表格的 title 就是之后写入用的区域地址前缀**（返回的 at 是平台实际采用的名字，"
                "重名时平台会改名，所以用返回值而不是你传进去的值）。"
                "写入内容仍然用 clouddoc_write_region。"
                "只建「页」，不建文件——新建整个文档用 clouddoc_create_document。"
                "仅聊天路径可用：批注授权的是它圈中的内容，尚不存在的页不在任何批注范围内。"
                "平台不支持时会明确拒绝——**这时如实说明并停下，不要改用 shell 去调平台命令行**，"
                "那条路不留回执，等于这次修改在系统里没有发生过。",
                {"type": "object", "properties": {
                    "doc_id": DOC_ID_PARAM,
                    "title": {"type": "string",
                              "description": "工作表名（表格必填，且就是区域地址前缀）。"
                                             "幻灯片：飞书必填，作为新页标题（平台会把内容完全相同的"
                                             "新增页请求合并成一页）；Google 的新页没有标题参数，"
                                             "传了也不会写进页面，标题请在新页建好后用 "
                                             "clouddoc_write_region 写入标题框"},
                }, "required": ["doc_id"]},
                self.add_page,
                parallel_safe=False,
            ),
        ]
