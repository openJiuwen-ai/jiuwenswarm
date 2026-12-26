"""The toolkit's core: bindings, document resolution and the rails every tool shares."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from jiuwenswarm.clouddoc.providers.base import (
    DEFAULT_CONVENTIONS_MARKER,
    DocProvider,
    ProviderError,
    summons,
)
from jiuwenswarm.clouddoc.tools.common import (
    _fail,
    _named_docs,
)
from jiuwenswarm.clouddoc.wording import normalize

logger = logging.getLogger(__name__)


def _ask_channel_available() -> bool:
    """Whether this session has a confirmation channel at all.

    The UI's Full Access maps to ``permissions.enabled: false``, and a disabled
    permission system does not soften the rail -- **the rail is never built**. So
    "always ask" cannot be implemented as asking there; its honest realization is a
    refusal that names the way back. Unreadable config reads as no channel: a floor
    that cannot verify its ground must hold, not yield.
    """
    try:
        from jiuwenswarm.clouddoc.settings import (
            deployment_config,
        )

        perms = deployment_config().get("permissions") or {}
        return bool(perms.get("enabled", False))
    except Exception:  # noqa: BLE001 - fail-closed: unverifiable = floor active
        return False


def _awaits_reply(comment: Any, me: str) -> bool:
    """An open comment that summons ``me`` and that the bot has not answered yet.

    Skips what the watcher never dispatches -- a comment an agent wrote, or the
    conventions comment -- or a chat write would wait for a turn that never comes.
    """
    by_agent = getattr(comment, "author_is_self", False) or getattr(comment, "author_is_service_account", False)
    if by_agent or comment.resolved or not summons(comment, me):
        return False
    if normalize(getattr(comment, "content", "") or "").startswith(normalize(DEFAULT_CONVENTIONS_MARKER)):
        return False
    return not any(getattr(r, "author_is_self", False) for r in (comment.replies or ()))


class ToolkitBase:
    """The state and the shared rails every tool group builds on."""

    def __init__(
        self,
        provider: DocProvider,
        *,
        turn_doc_id: Callable[[], str | None] | None = None,
        turn_comment_id: Callable[[], str | None] | None = None,
        turn_progress: Callable[[], dict] | None = None,
        turn_mode: Callable[[], str | None] | None = None,
        rail_overrides: dict | None = None,
        turn_address: Callable[[], str] | None = None,
        watched_docs: Callable[[], list] | None = None,
        connection_count: Callable[[], int] | None = None,
        user_text: Callable[[], str] | None = None,
        workmode_file: str | None = None,
        workmode_prefer_zh: bool = True,
        executor_label: str | None = None,
        ask_channel: bool | None = None,
        grant_checker: Callable[[str], bool] | None = None,
        harness_mode: str = "mandate",
    ) -> None:
        # The pre-write grant check, as a protocol rather than a registry class: the
        # mechanism needs "is this document's write authority still live", not a
        # particular storage. None selects the default (the gateway's cross-process
        # registry, imported lazily where it is used); an embedding host injects its
        # own checker.
        self._grant_checker = grant_checker
        # The deployment's chosen relationship with the harness. "mandate"
        # (default) is the full machinery; "direct" is the deliberate baseline --
        # adoption plus direct editing, errors normal, nothing to undo them with;
        # "recorded" is the config-only ablation tier (receipts without
        # interception) and appears in no UI. The subtractions below key off this
        # one field; an unknown value falls back to mandate, never to bare.
        self._harness_mode = harness_mode if harness_mode in ("mandate", "recorded", "direct") else "mandate"
        # Read-before-write (mandate mode): the documents this surface has read
        # in its lifetime. Shared documents change under other people's hands, so
        # writing from memory of an unread document is how their edits get
        # clobbered. It lives here rather than on a persona so every agent and
        # every surface carries it, not just the ones wearing the right card.
        self._read_docs: set[str] = set()
        # What the model has already been shown of each document: the body and the
        # addresses that came with it. A later read of the same content says so
        # instead of sending it again -- see ``read``.
        self._shown: dict[str, tuple[str, tuple]] = {}
        # Who commissions this surface's writes, for the receipt ledger. The chat
        # path's default is the person in the chat; an exported surface (the MCP
        # server) names its caller instead -- ``mcp:<client>`` -- so the history
        # separates a CLI's work from a conversation's at a glance.
        self._executor_label = str(executor_label or "chat")
        # Whether this surface has a confirmation channel at all. None means "ask
        # the deployment config" (the in-process default); an exported surface
        # passes False outright -- there is no dialog to raise, whatever the
        # config says -- so the confirmation floor holds by declaration, not by luck.
        self._ask_channel_override = ask_channel
        self._provider = provider
        # One document's text domain, cached. A connection reaches several formats now,
        # so the markup rule is a property of the document rather than of the provider;
        # the rail and the prompt must still read one answer, which is why it is looked
        # up here rather than guessed at each call site.
        self._domain_cache: dict[str, str] = {}
        # Titles seen during this message. The ambiguity rail needs every managed
        # document's title on every call, and each lookup is a platform round trip.
        # The cache is dropped when the person's message changes, so a document renamed
        # on the platform is seen by the next turn; a failed lookup is not kept.
        self._title_cache: dict[str, str] = {}
        self._title_cache_said: str | None = None
        # The order the first page of comments listed, per document, so later pages
        # continue it even while comments are added or resolved.
        self._comment_order: dict[str, list[str]] = {}
        self._scoped_window: tuple[int, int] | None = None
        self._memo: dict | None = None  # fetches remembered for one write call
        # (doc_id, comment_id) -> the revision an unknown-outcome write was checked against
        self._unknown_writes: dict[tuple[str, str], str] = {}
        self._turn_doc_id = turn_doc_id or (lambda: None)
        self._turn_comment_id = turn_comment_id or (lambda: None)
        self._turn_progress = turn_progress or (dict)
        # The watch level the turn was dispatched under, read from the same
        # snapshot as the ids. The pre-write checkpoint hands it to the registry so
        # a tier changed mid-turn intercepts the write rather than draining; None
        # (the chat path, or a surface without the snapshot) checks liveness only.
        self._turn_mode = turn_mode or (lambda: None)
        # Deployment overrides for the range rail's caps (config ``clouddoc.rail``).
        # They land here because this is where the rail runs; delivered anywhere else
        # they would be config keys that silently do nothing.
        self._rail_overrides = dict(rail_overrides or {})
        self._turn_address = turn_address or (lambda: "")
        # Per-document identity, read through ``_address_for``: a routed provider
        # answers with the owning connection's address, a single provider with the
        # turn's. Both paths must recognise the same mentions.
        # Which documents this connection watches. **The chat path has no doc_id
        # injected**, so without this the agent cannot name a single document it is
        # allowed to touch -- it asks the user to paste a link even though the panel
        # is already listing the document.
        self._watched_docs = watched_docs or (list)
        self._workmode_file = workmode_file
        self._workmode_prefer_zh = workmode_prefer_zh
        # A toolkit holds exactly one provider, hence one account, so the document list
        # covers **one connection**. With several configured, "there is only one document"
        # would be a statement about this connection that the model reads as a statement
        # about the deployment -- and the single-document fast path would then write into
        # a document the user never meant. The count is what lets the tool say so.
        self._connection_count = connection_count or (lambda: 1)
        # **Everything the user typed in this session, and nothing the model wrote.**
        # This is the only signal in the toolkit that the model cannot manufacture, and
        # the ambiguity rail below is built entirely on it. Reading the model's own
        # arguments would prove nothing: the model picks a doc_id and passes it, which
        # looks identical whether the user named the document or the model guessed.
        self._user_text = user_text or (lambda: "")

    # ------------------------------------------------------------ authorization

    @property
    def _mandate(self) -> bool:
        """True when the full harness governs this surface."""
        return self._harness_mode == "mandate"

    def _ask_channel(self) -> bool:
        """This surface's confirmation-channel fact, override first (see __init__)."""
        if self._ask_channel_override is not None:
            return bool(self._ask_channel_override)
        return _ask_channel_available()

    async def _rail_cfg(self, doc_id: str) -> Any:
        """The range-rail config for one document.

        Two things are the document's rather than the deployment's. The text domain,
        because a Feishu docx and a spreadsheet in one tenant disagree about whether an
        asterisk is content. And the quote limit, because the provider declares where
        its platform truncates a quote -- Google at about 418 code points -- and a
        rail that compared against the configured default of 400 without asking would
        refuse quotes in between that had not been truncated at all. A limit the
        deployment set explicitly stays in force when it is the stricter one.

        It is read here because here is where the rail actually runs.
        """
        from jiuwenswarm.clouddoc.edits.range_rail import RangeRailConfig

        allowed = {"adjacent_budget", "max_quote_chars", "max_insert_chars", "max_edits"}
        conf: dict[str, int] = {}
        for k, v in self._rail_overrides.items():
            if k not in allowed or v is None:
                continue
            try:
                conf[k] = int(v)
            except (TypeError, ValueError):
                logger.warning("[clouddoc] rail override %s=%r is not a number; ignored", k, v)
        cfg = RangeRailConfig(text_domain=await self._text_domain(doc_id), **conf)
        try:
            caps = await self._once("caps", doc_id)
        except Exception:  # noqa: BLE001 - a rail that cannot ask still has a default
            return cfg
        measured = getattr(caps, "max_quote_chars", None)
        if measured is None:
            return cfg
        from dataclasses import replace as _replace

        return _replace(
            cfg, max_quote_chars=min(int(measured), conf.get("max_quote_chars", int(measured))),
            # Markless truncation makes length-at-limit mean "cut off": the rail must
            # refuse those as truncated, not anchor the fragment (a silently
            # shortened quote is a silently shortened grant).
            quote_hard_limit=(
                int(measured)
                if getattr(caps, "quote_truncates_unmarked", False)
                else None
            ),
        )

    async def _once(self, what: str, doc_id: str) -> Any:
        """The document's capabilities or all its comments, fetched once per write call.

        Neither changes within one call, and on Google each fetch is a round trip
        against the Drive quota. Outside a write call (``_memo`` unset) every ask goes
        to the platform; a failure is never remembered.
        """
        if self._memo is not None and (what, doc_id) in self._memo:
            return self._memo[what, doc_id]
        if what == "caps":
            got = await self._provider.capabilities(doc_id)
        else:
            got = await self._provider.list_comments(doc_id, include_resolved=True)
        if self._memo is not None:
            self._memo[what, doc_id] = got
        return got

    async def _text_domain(self, doc_id: str) -> str:
        """This document's text domain, for the range rail's markup check.

        Falls back to the provider-wide value when a provider cannot answer for one
        document: refusing a legitimate proposal is a worse day than a
        slightly wrong markup rule, but far better than a tool call that raises.
        """
        cached = self._domain_cache.get(doc_id)
        if cached is not None:
            return cached
        domain = getattr(self._provider, "text_domain", "plain")
        fn = getattr(self._provider, "text_domain_for", None)
        if fn is not None:
            try:
                domain = await fn(doc_id)
            except Exception:
                logger.debug("text domain of %s not known; using %s", doc_id, domain, exc_info=True)
        self._domain_cache[doc_id] = domain
        return domain

    async def _resolve(self, doc_id: str | None) -> tuple[str | None, dict | None]:
        """Normalize doc_id and compare it against this turn's authorization scope.

        Returns ``(canonical_doc_id, error_payload)``; when error_payload is not None
        the caller should hand it straight back to the model.

        **On an unattended turn the bound value is used, whatever was passed.** A
        missing argument falls back to it -- without that, the model replies asking for
        the document ID and stops, since it has no way to know that 44-character
        string -- and an explicitly passed id that differs is overridden by it, with a
        warning logged. This loosens nothing: the id used is always precisely the value
        the gateway sent down.
        """
        bound = self._turn_doc_id()
        if bound:
            # **Unattended: the bound document wins outright, whatever was passed.**
            # Comparing and refusing on a mismatch would deadlock a turn it should
            # rescue. The id is 44 opaque characters the model has no way to know, yet
            # the generated schema marks the parameter required, so a model with nothing
            # to put there invents one (``9bb0542d2b3b2deb`` for a bound ``1vIKnZmo...``).
            # A refusal tells the model only that something was unauthorized, and the
            # turn dies having written nothing.
            #
            # Overriding is **stricter** than refusing, not looser: the write lands on
            # the gateway's document by construction, so a wrong id cannot reach a
            # document either way. What changes is that being wrong is no longer fatal.
            # The discrepancy still has to be visible, hence the log.
            if doc_id:
                try:
                    passed = self._provider.parse_doc_ref(str(doc_id))
                except Exception:  # noqa: BLE001 - parsed for the log line only
                    passed = doc_id
                if passed != bound:
                    logger.warning(
                        "[clouddoc] 模型传入的 doc_id 与本轮绑定不符，按绑定值执行: "
                        "passed=%s bound=%s", passed, bound,
                    )
            return bound, None
        if not doc_id:
            return None, _fail("缺少 doc_id")  # missing doc_id
        if not isinstance(doc_id, str):
            return None, _fail("doc_id 应为文档链接或 id 字符串。")
        try:
            canonical = self._provider.parse_doc_ref(doc_id)
        except ProviderError as exc:
            return None, _fail(str(exc))

        if bound is None:
            # Chat path. **The ambiguity rail lives here, at the one chokepoint every
            # document-taking tool passes through**, rather than on each tool: read,
            # list_comments, reply_comment and batch_edit all resolve
            # through this method, and a tool added later inherits the rail instead of
            # needing someone to remember it.
            #
            # Reading is gated too, not only writing. The failure this prevents need not
            # reach a write: a model that picks the wrong document, **reads** it, and
            # finds content that happens to match the request will tell the user it
            # drafted the plan there. A belief formed about the wrong document becomes a
            # false report, which is its own kind of damage.
            ambiguous = await self._ambiguous_target(canonical)
            if ambiguous is not None:
                return None, ambiguous
            return canonical, None
        if canonical != bound:
            # Pointing at another document inside an unattended session: a deterministic
            # refusal, not a fault.
            return None, _fail(
                "本轮只授权操作当前文档，请求的文档不在授权范围内"
            )
        return canonical, None

    def _resolve_comment(self, comment_id: str | None) -> tuple[str | None, dict | None]:
        """Narrow where a post can go to the one comment that triggered this turn.

        The same two reasons as doc_id: the model does not know the id, and binding it
        also tightens authorization -- unbound, an unattended agent could post a
        proposal under **any** comment in the document, including a thread other people
        are using.

        ``comment_id`` is an opaque id generated by Drive, not text anyone can write,
        so putting it in the authorization payload does not violate the rule that the
        scope carries no untrusted text.
        """
        bound = self._turn_comment_id()
        if bound:
            # Same rule as doc_id, and the same failure: a model with no id to give
            # invents one (``9bb0542d2b3b2deb`` for a thread Drive calls
            # ``AAACB_z5wdc``). The bound comment is the only one this turn may post under either way -- overriding
            # says so by construction instead of refusing and leaving the model to guess
            # again.
            if comment_id and comment_id != bound:
                logger.warning(
                    "[clouddoc] 模型传入的 comment_id 与本轮绑定不符，按绑定值执行: "
                    "passed=%s bound=%s", comment_id, bound,
                )
            return bound, None
        if bound is not None or self._turn_doc_id() is not None:
            # An unattended turn whose comment binding is empty or missing: there is
            # no comment this turn may post under, whatever the model passes.
            return None, _fail("本轮只授权回复触发这次作业的那条评论")
        if not comment_id or not isinstance(comment_id, str):
            return None, _fail("缺少 comment_id")
        return comment_id, None

    async def _pending_summons_refusal(self, doc_id: str) -> dict | None:
        """Refuse a chat write while the unattended path still owes this document a turn.

        Two writers on one document produce work that is thrown away. It applies only where
        that path can run: with no live watch, or in direct mode, nothing would answer the
        summons. The check is racy and changes no revision, so the revision pin does not
        cover a summons that arrives right after it passes.
        """
        if not (self._mandate and await self._unattended_live(doc_id)):
            return None
        blocked = await self._summoned_open(doc_id)
        if not blocked:
            return None
        return _fail(
            f"文档里还有 {len(blocked)} 条 @ 了你、值守回合尚未处理的任务"
            f"（{', '.join(blocked[:3])}）。现在改正文会和文档侧的处理撞车。"
            "等值守回合处理完再改，或请用户先解决这些批注；"
            "不要自行到批注里回复来「标记完成」。"
        )

    async def _title_or_empty(self, doc_id: str) -> str:
        said = self._user_text()
        if said != self._title_cache_said:
            self._title_cache, self._title_cache_said = {}, said
        if doc_id in self._title_cache:
            return self._title_cache[doc_id]
        try:
            title = str(await self._provider.title(doc_id) or "")
        except ProviderError:
            return ""
        if title:
            self._title_cache[doc_id] = title
        return title

    async def _ambiguous_target(self, doc_id: str) -> dict | None:
        """Refuse a read or write when several documents are managed and **the user
        never said which one**. None means the target is settled; otherwise a refusal
        to hand back.

        This exists because the prompt-level version of the same rule does not hold.
        The tool description already says, in bold, to stop and ask rather than pick by
        order, relevance or recency, and a model with two documents managed can still
        pick the one whose *title sounds more like the request*, report "I have drafted
        the plan in Q3 Launch Note", and in fact have written nothing at all. A rule that
        a model can decline to follow is not a boundary; this one is code, on the path
        every document-taking tool resolves through, and it fails closed.

        **What counts as the user having said which one**: the document's title, id, or
        link appearing in text the user typed. Nothing the model produced is consulted --
        it chose the doc_id being checked here, so treating that as evidence would make
        the check circular.

        A single managed document imposes nothing: there is no other document to confuse
        it with, and the chat path has always let "the shared doc" stand for it.

        The refusal names both the problem and the way out, because the model has to
        recover inside the same turn: ask the user, and the answer -- being user text --
        satisfies this check on the retry.
        """
        # **The unattended path is exempt, and must be.** There the gateway binds the
        # document that triggered the turn, so the target was never the model's to
        # choose; there is also no user text at all, so this check would refuse every
        # comment-triggered job and take the whole watcher path down with it.
        if self._turn_doc_id() is not None:
            return None

        watched = self._watched_docs() or []
        if len(watched) < 2:
            return None

        said = self._user_text()
        # Every candidate's title is needed, not only the target's: a title the
        # person said may sit inside another candidate's longer title, and only the
        # longer one is then named (see ``_named_docs``). A title that cannot be read
        # leaves only the id to match on -- for the target that is the fail-closed
        # direction, since a transient error must not become a licence to write.
        titles: dict[str, str] = {}
        watched_ids: list[str] = []
        for raw in watched:
            try:
                other = str(self._provider.parse_doc_ref(str(raw)))
            except ProviderError:
                continue
            watched_ids.append(other)
            titles[other] = await self._title_or_empty(other)
        if doc_id not in titles:
            titles[doc_id] = await self._title_or_empty(doc_id)
        named = _named_docs({i: [i, t] for i, t in titles.items()}, said)
        if doc_id in named:
            return None

        names = [titles[i] or i for i in watched_ids]
        named_by_user = [titles[i] or i for i in watched_ids if i in named and i != doc_id]

        # **When the user has already named one, say which.** The rail keeps the whole
        # session's user text, so an earlier answer still counts -- but the model does
        # not reliably carry that forward, and can pick the same wrong document turn
        # after turn after the user has confirmed the other one. A
        # refusal that only says "the user did not say" leaves it guessing again; naming
        # the confirmed document turns the refusal into a correction it can act on.
        if len(named_by_user) == 1:
            return _fail(
                f"用户点名的是「{named_by_user[0]}」，而这次请求的是另一篇。"
                f"当前纳管 {len(names)} 篇（{'、'.join(names[:5])}）。"
                f"要操作「{named_by_user[0]}」就用它的 doc_id 重试；"
                "若确实是别的那篇，请先问用户确认——写错文档没有撤销。",
                reason="ambiguous_document",
                candidates=names,
                user_named=named_by_user[0],
            )

        return _fail(
            f"当前纳管了 {len(watched)} 篇文档（{'、'.join(names[:5])}），"
            "而用户没有说要改哪一篇——标题、链接、文档 id 都没出现在用户的话里。"
            "**不要替用户挑一篇**：写错文档没有撤销。"
            "请先问用户是哪一篇，拿到明确答复后再改。",
            reason="ambiguous_document",
            candidates=names,
        )

    @staticmethod
    async def _unattended_live(doc_id: str) -> bool:
        """Whether the unattended path could dispatch for this document now.

        The embedding host's registry answers when present; a standalone
        deployment has no watcher at all, so the collision the mutex guards
        against cannot happen and the answer is False.
        """
        try:
            from jiuwenswarm.clouddoc.authority.watch_registry import WatchRegistry

            return bool(WatchRegistry().check(doc_id).dispatchable)
        except ImportError:
            return False
        except Exception:  # noqa: BLE001 - an unreadable registry must not block chat
            return False

    def _address_for(self, doc_id: str | None) -> str:
        """This connection's own address for ``doc_id``.

        A routed provider knows which connection adopted the document and answers
        with that connection's identity; a single provider, or a document nobody
        adopted, falls back to the turn's address. Normalised the same way the
        watcher normalises its own: stripped, compared case-insensitively by callers.
        """
        fn = getattr(self._provider, "address_for", None)
        if doc_id and callable(fn):
            try:
                found = str(fn(doc_id) or "").strip()
            except Exception:  # noqa: BLE001 - an identity lookup must not fail a read
                found = ""
            if found:
                return found
        return str(self._turn_address() or "").strip()

    async def _summoned_open(self, doc_id: str) -> list[str]:
        """Comments that will produce an unattended turn and have not had one yet.

        The mutex below refuses a chat write while one is outstanding, so this asks the
        trigger gate itself: a list keyed on a signal the gate does not act on would block
        chat forever on a turn that never comes. Handled means this agent has posted in the
        thread, not that a person resolved it; counting open but handled comments would
        block chat for as long as the comment lives.
        """
        me = self._address_for(doc_id)
        if not me:
            return []
        try:
            cs = await self._once("comments", doc_id)
        except ProviderError:
            return []
        return [c.comment_id for c in cs if _awaits_reply(c, me)]

    async def _progress(self, key: str) -> None:
        """Say what this turn is doing, over the watcher's placeholder.

        Narration, and it fails silently on purpose. An unattended turn is three to
        four sequential model calls -- most of a minute against a live document -- and
        a thread showing one unchanging "Working on it…" for the whole of it cannot be
        told from a hang.

        Three properties keep it from becoming a liability:

        * **No model round trip.** The steps already happen; this reports them from
          inside the tools that perform them. A tool the model had to call to report
          progress would cost a whole extra call -- several seconds each -- and make
          the turn it describes slower than the silence it replaced.
        * **Never a write to the document.** It rewrites one reply the watcher
          already posted in the thread it was summoned into, so it adds nothing to
          the document and nothing new to the thread.
        * **Never fatal.** Any failure is swallowed: a note about the work must not
          be able to cost the work. Unattended only -- outside a watch turn there is
          no placeholder and nothing is said.
        """
        try:
            got = self._turn_progress() or {}
            rid = got.get("reply_id") if isinstance(got, dict) else None
            doc_id = self._turn_doc_id()
            cid = self._turn_comment_id()
            if not (rid and doc_id and cid):
                return
            from jiuwenswarm.clouddoc.wording import tool_msg

            # The watcher chose the language from the comment that summoned the turn,
            # which is the only place that text is in hand; "一" is a sample that
            # reads as Chinese, "" as English.
            sample = "一" if got.get("lang") == "zh" else ""
            await self._provider.update_reply(doc_id, cid, rid, tool_msg(key, sample))
        except Exception:
            logger.debug("[clouddoc] 进度提示写入失败，忽略", exc_info=True)
