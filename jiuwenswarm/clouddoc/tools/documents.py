"""Documents as a whole: listing, creating, sharing, trashing, and the working-style file."""

from __future__ import annotations

import logging
import re
from typing import Any

from jiuwenswarm.clouddoc.providers.base import (
    ProviderError,
    list_accessible,
)
from jiuwenswarm.clouddoc.tools.base import ToolkitBase
from jiuwenswarm.clouddoc.tools.cards import (
    Tool,
)
from jiuwenswarm.clouddoc.tools.common import (
    DOC_ID_PARAM,
    _fail,
    _named_docs,
    _ok,
    _outcome_unknown,
    make_tool,
)

logger = logging.getLogger(__name__)


# How many addresses one share may name. Each is its own platform call and receipt,
# and the call has a time limit; a longer list is several requests.
_MAX_SHARE_ADDRESSES = 20


def _lifecycle_receipt(
    sink: Any, doc_id: str, op: str, subject: dict, *, commit: bool = True,
    executor: str = "chat",
) -> str:
    """Record one lifecycle act. Fail-soft on the ledger itself: the act the person
    approved must not die on audit plumbing, but the caller gets "" back and the
    panel shows nothing for it -- the same posture the edit path takes.

    ``executor`` names who commissioned the act. These tools run only on the attended
    chat path, so it is the person in the conversation.
    """
    if sink is None:
        return ""
    try:
        rid = sink.begin(doc_id, [], highlight=False, executor=executor, source="",
                         op=op, subject=subject)
        if commit:
            sink.commit(rid, revision_after=None)
        return str(rid)
    except Exception:
        logger.exception("[clouddoc] lifecycle receipt failed op=%s doc=%s", op, doc_id)
        return ""


def _settle(sink: Any, rid: str, exc: ProviderError | None = None) -> None:
    """Commit or abort a lifecycle receipt after the platform answered, fail-soft.

    The platform has already acted (or refused) by now, so a ledger failure here must
    not turn into an exception the caller sees. A failure whose outcome is unknown
    leaves the receipt pending: that is the only record that the act may have landed.
    """
    if not rid:
        return
    try:
        if exc is None:
            sink.commit(rid, revision_after=None)
        elif not _outcome_unknown(exc):
            sink.abort(rid, reason=f"{exc.kind}: {exc}")
    except Exception:
        logger.exception("[clouddoc] lifecycle receipt settle failed rid=%s", rid)


def _addresses(share_with: Any) -> list[str]:
    """The share addresses, trimmed and de-duplicated case-insensitively, in order."""
    out: list[str] = []
    seen: set[str] = set()
    for item in share_with if isinstance(share_with, list) else []:
        if not isinstance(item, str) or not item.strip():
            continue
        if item.strip().casefold() not in seen:
            seen.add(item.strip().casefold())
            out.append(item.strip())
    return out


class DocumentTools(ToolkitBase):

    @property
    def _created_docs(self) -> set[str]:
        """Documents this toolkit created in this session; lifecycle acts may reach them."""
        return self.__dict__.setdefault("_created_docs_set", set())

    def _unsaid_address(self, emails: list[str]) -> str | None:
        """The first address the person never typed, if any.

        The model sees addresses the person did not give -- commenters in a read,
        text inside a document -- and a share hands the document to whoever it names.
        So an address counts only if it appears whole in the person's own words:
        "b@x.com" is not given by someone who typed "bob@x.com".
        """
        said = self._user_text()
        for e in emails:
            if not re.search(rf"(?<![\w.@+-]){re.escape(e)}(?![\w@+-]|\.\w)", said, re.IGNORECASE):
                return e
        return None

    def _lifecycle_target_refusal(self, doc_id: str) -> dict | None:
        """Lifecycle acts reach the documents this agent manages, or one it just made."""
        if doc_id in self._created_docs:
            return None
        for raw in self._watched_docs() or []:
            try:
                if str(self._provider.parse_doc_ref(str(raw))) == doc_id:
                    return None
            except ProviderError:
                continue
        return _fail("这篇文档不在纳管列表里，不能对它做共享或移入回收站。请先在 Docs 面板纳管。")

    # ------------------------------------------------------------ registration

    async def list_documents(self) -> dict:
        """The documents this agent watches, so chat can name one without being told.

        Deliberately **not** in ``UNATTENDED_ALLOWLIST``: a comment-triggered turn is
        scoped to the document that triggered it, and handing it the full list would
        widen what it can see past the thing it was asked about.

        Titles are a convenience -- they cost one Drive call and the list is still
        useful without them, so a provider failure degrades to ids rather than an error.
        """
        if self._turn_doc_id() is not None:
            # Defence in depth: the tool is on UNATTENDED_DENYLIST, and refuses here
            # too, so a host that forgets to filter the tool list still cannot reach it.
            return _fail("无人值守回合不提供本工具：批注只授权它圈中的那段内容。")
        ids: list[str] = []
        for raw in self._watched_docs() or []:
            try:
                ids.append(str(self._provider.parse_doc_ref(str(raw))))
            except ProviderError:
                continue
        if not ids:
            return _ok(documents=[], detail="当前连接没有纳管任何文档。")

        titles: dict[str, str] = {}
        # **The format, alongside the title.** ``list_accessible_documents`` carries
        # it, and without it every entry looks alike: a request like "look at the
        # slide deck I just added" has nothing to match on but a guess at the title,
        # and an agent asked to handle a comment on a newly added deck finds rows it
        # cannot tell apart and stops there.
        kinds: dict[str, str] = {}
        try:
            # The managed ids ride along: Feishu derives the wiki space to walk from
            # them, and without the seed a cold process lists nothing on that platform.
            for summary in await list_accessible(self._provider, ids):
                titles[summary.doc_id] = summary.title
                if summary.kind:
                    kinds[summary.doc_id] = summary.kind
        except Exception as exc:  # noqa: BLE001 - titles are a convenience
            logger.warning("[clouddoc] title lookup failed (%s)", getattr(exc, "kind", type(exc).__name__))

        # A listing does not reach every document: a Feishu app cannot enumerate what
        # is shared with it, so its adopted documents come back as bare tokens with no
        # title and no format. The model would then read each one to learn what it is
        # -- and the ambiguity rail, rightly, refuses reads of documents nobody named.
        # One metadata call per unlisted document fills the gap.
        for i in ids:
            if not titles.get(i):
                try:
                    titles[i] = await self._provider.title(i)
                except Exception:
                    logger.debug("title of %s not readable", i, exc_info=True)
            if not kinds.get(i):
                try:
                    kinds[i] = str(await self._provider.doc_kind(i) or "")
                except Exception:
                    logger.debug("format of %s not readable", i, exc_info=True)

        # **Mark the one the user has already named.** The ambiguity rail keeps the whole
        # session's user text, so an answer given several turns ago still authorizes that
        # document -- but the model does not reliably carry the choice forward, and can
        # go back to the other one on the next turn, be refused, and have to ask again.
        # A correction after the fact costs a wrong guess every turn; this comes first.
        named_ids = _named_docs({i: [i, titles.get(i, "")] for i in ids}, self._user_text())
        docs = []
        confirmed: list[str] = []
        for i in ids:
            title = titles.get(i, "")
            # The same matcher as the ambiguity rail, so the hint and the rail agree.
            named = i in named_ids
            entry = {"doc_id": i, "title": title, "user_named": named}
            if kinds.get(i):
                entry["kind"] = kinds[i]
            # Which platform holds it, so the model need not guess from the id's
            # shape, which is not a promise.
            owner = getattr(self._provider, "owner", None)
            try:
                host = owner(i) if owner else self._provider
                if getattr(host, "kind", ""):
                    entry["platform"] = str(host.kind)
            except Exception:
                logger.debug("platform of %s not resolved", i, exc_info=True)
            docs.append(entry)
            if named:
                confirmed.append(title or i)

        notes = []
        if len(confirmed) == 1 and len(ids) > 1:
            notes.append(
                f"用户在本次会话里已指明「{confirmed[0]}」。"
                "除非这次的话里明确换了另一篇，就用它，不要重新挑。"
            )
        # Say it plainly when the list is partial, so "only one" cannot be mistaken for
        # "only one anywhere". A routed provider lists every connection, so it is not.
        routed = getattr(self._provider, "for_platform", None) is not None
        if self._connection_count() > 1 and not routed:
            notes.append(
                "注意：本列表只覆盖当前连接的文档，其他连接下的文档不在其中。"
                "若用户指的可能是别的文档，先问清楚。"
            )
        return _ok(documents=docs, detail="".join(notes))

    async def create_document(
        self,
        title: str | None = None,
        share_with: list[str] | None = None,
        platform: str | None = None,
    ) -> dict:
        """Create a document and share it, as one operation.

        ``platform`` names where the document is born ("google" or "feishu") when the
        deployment has connections on more than one (pass it when the person names one);
        without a choice the routed provider's default connection creates it.

        **Sharing is part of creation, not an optional extra.** The document is born in
        the service account's Drive, where no person can see it; created without a
        share, the model would report a URL that 404s for the very person who asked.
        That is why an empty ``share_with`` is refused rather than defaulted.

        Every address must appear in the person's own words (``_unsaid_address``), so
        a document cannot be handed to an address the model picked up elsewhere.

        Chat path only. An unattended turn is bound to one existing document; creating
        new ones from a comment trigger would let a runaway loop mint documents nobody
        asked for.
        """
        if self._turn_doc_id() is not None:
            return _fail("无人值守回合不允许创建文档。")
        # This act hands out access, so it needs a confirmation channel. Full Access
        # has none, and there it is refused with the way back named.
        if not self._ask_channel():
            return _fail(
                "创建并共享文档会授予新的访问权限（授权类动作），而当前会话是 Full Access"
                "——没有确认通道，按底线拒绝。请把会话权限切回逐项确认（default）后重试。"
            )
        if not isinstance(title, str) or not title.strip():
            return _fail("缺少 title。")
        emails = _addresses(share_with)
        if not emails:
            return _fail(
                "缺少 share_with：新文档存放在服务账号名下，不共享就没有人能打开。"
                "请让用户给出要共享的地址（Google 为邮箱；飞书为 open_id 或邮箱）。"
            )
        if len(emails) > _MAX_SHARE_ADDRESSES:
            return _fail(f"一次最多共享给 {_MAX_SHARE_ADDRESSES} 个地址（本次 {len(emails)} 个）。")
        unsaid = self._unsaid_address(emails)
        if unsaid:
            return _fail(f"地址 {unsaid!r} 不在用户的话里。共享地址只能来自用户亲口给出的，请向用户确认。")
        # Where the document is born. A routed provider spans several platforms and
        # creates on its default unless the caller names one, and
        # a platform this deployment lacks is refused rather than silently redirected.
        target = self._provider
        want = (platform or "").strip().lower() if isinstance(platform, str) else ""
        if want:
            pick = getattr(self._provider, "for_platform", None)
            if pick is not None:
                target = pick(want)
            elif str(getattr(self._provider, "kind", "")).lower() != want:
                target = None
            if target is None:
                return _fail(f"当前部署没有「{want}」平台的连接，无法在该平台建档。")
        # Receipts are recorded where the ledger is wired; the attended chat path
        # tolerates its absence as batch_edit does, since a person confirms each act.
        sink = getattr(target, "receipt_sink", None)
        try:
            doc_id = await target.create_document(title.strip())
        except ProviderError as exc:
            if _outcome_unknown(exc):
                return _fail(
                    f"创建结果未知（{exc.kind}）：{exc}。**不要重试**——重试可能建出第二篇。"
                    "请让用户在平台里看一下文档是否已经建好。",
                    status="unknown",
                )
            if "quota" in str(exc).lower():
                # Not a quota problem at all: consumer Google gives service accounts
                # **zero** Drive storage, so an SA cannot own files, and Drive reports
                # that as "storage quota exceeded". Relaying that message would send
                # the user off to empty a trash folder that was never full.
                return _fail(
                    "创建失败：此部署的服务账号没有 Drive 存储空间"
                    "（个人 Google 账号下服务账号不能名下持有文件）。"
                    "请让用户自己新建文档并共享给本账号。"
                )
            return _fail(f"创建失败（{exc.kind}）：{exc}")
        doc_id = str(doc_id)
        self._created_docs.add(doc_id)
        # The creator knows the new document's content -- it is empty -- so the
        # read-before-write ledger admits it at birth.
        self._read_docs.add(doc_id)
        # A routed provider records which connection owns a document it creates
        # itself; teaching it again is only needed when a specific connection was
        # picked, and teaching it the router itself would route the router to itself.
        learn = getattr(self._provider, "learn", None)
        if learn is not None and target is not self._provider:
            learn(doc_id, target)
        # The creation's receipt is written after the platform returns the id, since
        # the id is what the ledger is keyed by; it is committed at once because the
        # act is already done.
        create_rid = _lifecycle_receipt(
            sink, doc_id, "create", {"title": title.strip()}, executor=self._executor_label,
        )
        shared, failed, share_rids = await self._share_each(target, sink, doc_id, emails)
        # From the provider, not a template: this link is handed to a person, and it
        # depends on the platform and the format.
        url = target.doc_url(doc_id, "document")
        # Adoption is the panel's, and it only happens by itself where discovery can
        # see the new document. Google lists the account's whole Drive. Feishu
        # discovery walks the wiki spaces the managed documents live in, and a
        # document the app creates is born in the app's own space, outside any of
        # them, so the honest instruction there is to paste the link.
        auto = getattr(target, "kind", "") == "google"
        adopt = ("在 Docs 面板刷新后它会被自动纳管。" if auto
                 else "请用户把链接粘贴到 Docs 面板完成纳管——新建文档在应用自己的空间里，"
                      "面板的自动发现只覆盖应用所在的知识库空间。")
        notes = [f"文档已创建。把链接给用户；{adopt}"]
        if failed:
            # A partial share must be loud: the document exists, but someone the user
            # named cannot open it, and only the user can decide what to do about that.
            notes.append(f"以下地址共享失败，需要告知用户：{'、'.join(failed)}")
        payload = {
            "doc_id": doc_id, "url": url, "shared_with": shared,
            "receipt_id": create_rid, "share_receipt_ids": share_rids,
        }
        if not shared and any("结果未知" in x for x in failed):
            return _fail(f"{''.join(notes)}共享结果未知，请用户在平台上核对谁能打开。", status="unknown", **payload)
        if not shared:
            # Created, but nobody can open it: that is not the success the person asked
            # for, and the model must not report it as one.
            return _fail(f"{''.join(notes)}文档已建好但没有任何人能打开它。", **payload)
        return _ok(detail="".join(notes), **payload)

    async def _share_each(
        self, target: Any, sink: Any, doc_id: str, emails: list[str],
    ) -> tuple[list[str], list[str], list[str]]:
        """Share with each address, one receipt each; (shared, failed, receipt ids)."""
        shared: list[str] = []
        failed: list[str] = []
        rids: list[str] = []
        for email in emails:
            rid = _lifecycle_receipt(
                sink, doc_id, "share", {"email": email, "role": "writer"},
                commit=False, executor=self._executor_label,
            )
            try:
                await target.share_document(doc_id, email)
            except ProviderError as exc:
                _settle(sink, rid, exc)
                failed.append(
                    f"{email}（结果未知，不要重试，请用户在平台上核对）" if _outcome_unknown(exc)
                    else f"{email}（{exc.kind}）"
                )
                continue
            _settle(sink, rid)
            shared.append(email)
            if rid:
                rids.append(rid)
        return shared, failed, rids

    def _lifecycle_gate(self, what: str) -> dict | None:
        """The two refusals every lifecycle act shares: no unattended turn may perform
        one, and one with no confirmation channel is refused rather than performed
        silently (the always-ask floor realized where asking is impossible).
        """
        if self._turn_doc_id() is not None:
            return _fail(f"无人值守回合不允许{what}。")
        if not self._ask_channel():
            return _fail(
                f"{what}会改变他人对文档的访问（底线类动作），而当前会话是 Full Access"
                "——没有确认通道，按底线拒绝。请把会话权限切回逐项确认（default）后重试。"
            )
        return None

    async def share_document(
        self, doc_id: str | None = None, share_with: list[str] | None = None,
    ) -> dict:
        """Grant addresses write access to a managed document, one receipt per address.

        As for creation, every address must appear in the person's own words. Each
        share is its own receipt, so the history shows each address separately.
        """
        refused = self._lifecycle_gate("共享文档")
        if refused:
            return refused
        doc_id, err = await self._resolve(doc_id)
        if err:
            return err
        refused = self._lifecycle_target_refusal(doc_id)
        if refused:
            return refused
        emails = _addresses(share_with)
        if not emails:
            return _fail("缺少 share_with：请让用户给出要共享的地址（Google 为邮箱；飞书为 open_id 或邮箱）。")
        if len(emails) > _MAX_SHARE_ADDRESSES:
            return _fail(f"一次最多共享给 {_MAX_SHARE_ADDRESSES} 个地址（本次 {len(emails)} 个）。")
        unsaid = self._unsaid_address(emails)
        if unsaid:
            return _fail(f"地址 {unsaid!r} 不在用户的话里。共享地址只能来自用户亲口给出的，请向用户确认。")
        sink = getattr(self._provider, "receipt_sink", None)
        shared, failed, rids = await self._share_each(self._provider, sink, doc_id, emails)
        notes = []
        if shared:
            notes.append(f"已共享给：{'、'.join(shared)}。")
        if failed:
            notes.append(f"以下地址共享失败，需要告知用户：{'、'.join(failed)}")
        if not shared:
            return _fail("".join(notes) or "没有地址共享成功。")
        return _ok(doc_id=doc_id, shared_with=shared, receipt_ids=rids, detail="".join(notes))

    async def trash_document(self, doc_id: str | None = None) -> dict:
        """Move a managed document to the platform's trash, with a receipt.

        Bringing it back is the platform's recycle bin; the receipt records the act.
        """
        refused = self._lifecycle_gate("移入回收站")
        if refused:
            return refused
        doc_id, err = await self._resolve(doc_id)
        if err:
            return err
        refused = self._lifecycle_target_refusal(doc_id)
        if refused:
            return refused
        sink = getattr(self._provider, "receipt_sink", None)
        rid = _lifecycle_receipt(
            sink, str(doc_id), "trash", {}, commit=False, executor=self._executor_label,
        )
        try:
            await self._provider.trash_document(doc_id)
        except ProviderError as exc:
            _settle(sink, rid, exc)
            if _outcome_unknown(exc):
                return _fail(
                    f"移入回收站的结果未知（{exc.kind}）：{exc}。不要重试，请用户在平台上核对。",
                    status="unknown",
                )
            return _fail(f"移入回收站失败（{exc.kind}）：{exc}")
        _settle(sink, rid)
        self._created_docs.discard(doc_id)
        self._read_docs.discard(doc_id)
        return _ok(
            doc_id=doc_id, receipt_id=rid,
            detail="已移入回收站。如需恢复，请让用户在平台的回收站里操作（Google 云端硬盘 / 飞书回收站）。",
        )

    async def workmode_get(self) -> dict:
        """Read the deployment working-style file (style only, never permissions)."""
        if self._turn_doc_id() is not None:
            return _fail("无人值守回合不提供本工具：批注只授权它圈中的那段内容。")
        try:
            from jiuwenswarm.clouddoc.workmode import (
                load_workmode,
                resolve_workmode_path,
            )
        except Exception as exc:  # noqa: BLE001 - style tool: report, never raise
            return _fail(f"workmode 模块不可用：{exc}")

        wm = load_workmode(self._workmode_file, prefer_zh=self._workmode_prefer_zh)
        return _ok(
            text=wm.text,
            source=wm.source,
            path=str(resolve_workmode_path(self._workmode_file)),
            detail="内容来自内置模板（尚未有自定义文件）" if wm.source == "builtin" else "内容来自工作方式文件",
        )

    async def workmode_edit(self, old_string: str = "", new_string: str = "") -> dict:
        """Unique-match edit of the working-style file. Chat path only -- the tool sits
        in UNATTENDED_DENYLIST, so conventions cannot rewrite conventions.
        """
        if self._turn_doc_id() is not None:
            # Defence in depth: the tool is on UNATTENDED_DENYLIST, and refuses here
            # too, so a host that forgets to filter the tool list still cannot reach it.
            return _fail("无人值守回合不提供本工具：批注只授权它圈中的那段内容。")
        try:
            from jiuwenswarm.clouddoc.workmode import edit_workmode
        except Exception as exc:  # noqa: BLE001 - style tool: report, never raise
            return _fail(f"workmode 模块不可用：{exc}")

        out = edit_workmode(
            self._workmode_file,
            old_string,
            new_string or "",
            prefer_zh=self._workmode_prefer_zh,
        )
        if not out.get("ok"):
            return _fail(str(out.get("detail") or "工作方式文件未修改。"),
                         **{k: v for k, v in out.items() if k not in ("ok", "detail", "error")})
        # The working-style file is deployment configuration, not a shared document:
        # it has no ledger entry and no panel row. Said here so the model does not
        # invent a receipt number for it.
        out["detail"] = (
            f"{out.get('detail') or ''} 工作方式文件没有回执编号，也不在修改履历里；"
            "要撤回就再改一次把原文换回来。"
        )
        return out

    def _documents_tools(self) -> list[Tool]:
        return [
            make_tool(
                "clouddoc_create_document",
                "创建一篇新的云文档并共享给指定地址，返回链接。"
                "**share_with 必填**：新文档存放在服务账号名下，不共享就没有人能打开——"
                "地址必须来自用户亲口给出的（Google 为邮箱；飞书为 open_id 或邮箱），不要猜。"
                "用户说明了平台（飞书/Google）时传 platform。"
                "创建后把链接原样告诉用户，并转达返回的纳管说明。",
                {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "文档标题。"},
                        "share_with": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "要共享的地址（编辑权限），必须出现在用户的话里。",
                        },
                        "platform": {
                            "type": "string",
                            "enum": ["google", "feishu"],
                            "description": "在哪个平台建档；用户没说则省略。",
                        },
                    },
                    "required": ["title", "share_with"],
                },
                self.create_document,
                parallel_safe=False,
            ),
            make_tool(
                "clouddoc_share_document",
                "把一篇已纳管的云文档共享给指定地址（编辑权限）。"
                "地址必须来自用户亲口给出的（Google 为邮箱；飞书为 open_id 或邮箱），不要猜。"
                "每个地址各留一条回执；收回共享由用户在平台上操作。",
                {
                    "type": "object",
                    "properties": {
                        "doc_id": DOC_ID_PARAM,
                        "share_with": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "要共享的地址，必须出现在用户的话里。",
                        },
                    },
                    "required": ["doc_id", "share_with"],
                },
                self.share_document,
                parallel_safe=False,
            ),
            make_tool(
                "clouddoc_trash_document",
                "把一篇已纳管的云文档移入平台回收站。只在用户明确要求关闭/删除这篇文档时用；"
                "恢复由用户在平台的回收站里操作（飞书没有恢复接口）——"
                "结果里会说明，原样转达。",
                {
                    "type": "object",
                    "properties": {"doc_id": DOC_ID_PARAM},
                    "required": ["doc_id"],
                },
                self.trash_document,
                parallel_safe=False,
            ),
            make_tool(
                "clouddoc_list_documents",
                "列出当前纳管的云文档（doc_id、标题、kind，以及 user_named）。"
                "kind 是格式：document 文档 / spreadsheet 表格 / presentation 幻灯片。"
                "用户说「那个幻灯片」「我加的表格」时，按 kind 认，别猜标题。"
                "用户说「共享的文档」「那篇文档」而没有给链接时，先用它确定是哪一篇。"
                "**user_named=true 表示用户在本次会话里已经指明过这一篇**——"
                "除非用户这次明确换了另一篇，就直接用它，不要重新挑。"
                "只有一篇就直接用。有多篇且都没被指明时，按标题匹配用户的说法；"
                "**若不能唯一确定是哪一篇，必须停下来问**——"
                "不要按顺序、相关性或最近修改时间挑一篇。写错文档没有撤销。"
                "返回的 platform 说明文档在哪个平台。"
                "**撤销某次改动要用平台自己的版本历史**（Google 的「版本记录」/飞书的「历史版本」），"
                "你没有回退工具；用户要撤销时告诉他去那里，并给出文档链接。"
                "**「只允许某人 @ 你」这类权限规则由用户在 Docs 面板设置**，"
                "不要写进记忆或工作方式文件，那里写了也不生效。",
                {"type": "object", "properties": {}},
                self.list_documents,
            ),
            make_tool(
                "clouddoc_workmode_get",
                "查看当前的工作方式（部署级风格约定：语气、批注处理习惯、攒批节奏）。"
                "修改前先用它取原文。",
                {"type": "object", "properties": {}},
                self.workmode_get,
            ),
            make_tool(
                "clouddoc_workmode_edit",
                "修改工作方式：old_string 在文件中唯一匹配后替换为 new_string。"
                "只承载风格——权限类语句（能否修改、是否确认、范围）写了也不生效，"
                "那些由代码强制。",
                {
                    "type": "object",
                    "properties": {
                        "old_string": {"type": "string"},
                        "new_string": {"type": "string"},
                    },
                    "required": ["old_string", "new_string"],
                },
                self.workmode_edit,
                parallel_safe=False,
            ),
        ]
