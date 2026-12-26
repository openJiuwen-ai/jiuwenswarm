import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

/**
 * Regression for #7285: an in-flight search must not repaint the results after
 * the user has typed a different keyword.
 *
 * The side-panel module talks to `document` and `chrome.storage` at import
 * time, so this test installs a minimal DOM and a controllable storage stub
 * before importing the production module. That lets the two reads finish in the
 * wrong order (second query first), which is what produced the stale results.
 */

type FakeNode = {
  tagName: string;
  value: string;
  textContent: string;
  className: string;
  style: { cssText: string };
  children: FakeNode[];
  classList: { add(): void; remove(): void };
  appendChild(child: FakeNode): void;
  addEventListener(): void;
  focus(): void;
  querySelectorAll(): FakeNode[];
  innerHTML: string;
};

function createNode(tagName: string): FakeNode {
  const node: FakeNode = {
    tagName,
    value: "",
    textContent: "",
    className: "",
    style: { cssText: "" },
    children: [],
    classList: { add() {}, remove() {} },
    appendChild(child: FakeNode) {
      node.children.push(child);
    },
    addEventListener() {},
    focus() {},
    querySelectorAll() {
      return [];
    },
    innerHTML: "",
  };
  let html = "";
  Object.defineProperty(node, "innerHTML", {
    get: () => html,
    set: (value: string) => {
      html = value;
      if (value === "") node.children.length = 0;
    },
  });
  return node;
}

function textOf(node: FakeNode): string {
  return `${node.textContent} ${node.children.map(textOf).join(" ")}`;
}

const elements: Record<string, FakeNode> = {
  search: createNode("div"),
  "search-input": createNode("input"),
  "search-results": createNode("div"),
  "search-close": createNode("button"),
};

const pendingReads: Array<(value: unknown) => void> = [];
const inputListeners: Array<() => void> = [];

// The module schedules its debounce through `window`, which the node test
// environment does not provide.
(globalThis as unknown as { window: unknown }).window = {
  setTimeout: (...args: Parameters<typeof setTimeout>) => setTimeout(...args),
  clearTimeout: (handle: ReturnType<typeof setTimeout>) => clearTimeout(handle),
};

globalThis.document = {
  getElementById: (id: string) => elements[id] ?? null,
  createElement: (tagName: string) => createNode(tagName),
} as unknown as Document;

globalThis.chrome = {
  storage: {
    local: {
      get: () => new Promise(resolve => pendingReads.push(resolve)),
      set: async () => undefined,
    },
  },
  tabs: { create() {} },
} as unknown as typeof chrome;

// Capture the input handler so a test can type without a real event system.
(elements["search-input"] as unknown as { addEventListener: (type: string, handler: () => void) => void }).addEventListener = (
  type,
  handler,
) => {
  if (type === "input") inputListeners.push(handler);
};

const { openSearch, closeSearch } = await import("../src/sidepanel/search");

function pinnedPages(...titles: string[]) {
  return {
    jiuwen_pinned_pages: titles.map((title, index) => ({
      id: `page-${index}`,
      sessionId: "session-1",
      pinnedAt: 0,
      context: { title, url: `https://example.com/${title.toLowerCase()}`, text: `${title} body` },
    })),
  };
}

async function flush(): Promise<void> {
  await new Promise(resolve => setTimeout(resolve, 0));
  await Promise.resolve();
}

function renderedText(): string {
  return elements["search-results"].children.map(textOf).join(" ");
}

function typeInput(value: string): void {
  elements["search-input"].value = value;
  inputListeners.forEach(handler => handler());
}

describe("side-panel search", () => {
  beforeEach(() => {
    pendingReads.length = 0;
    elements["search-results"].innerHTML = "";
    elements["search-input"].value = "";
  });

  it("does not let a slower earlier query overwrite the current keyword", async () => {
    openSearch("alpha");
    await flush();
    expect(pendingReads).toHaveLength(1);

    openSearch("beta");
    await flush();
    expect(pendingReads).toHaveLength(2);

    // The beta read finishes first, then the stale alpha read lands.
    pendingReads[1](pinnedPages("Beta page"));
    await flush();
    pendingReads[0](pinnedPages("Alpha page"));
    await flush();

    expect(elements["search-input"].value).toBe("beta");
    expect(renderedText()).toContain("Beta page");
    expect(renderedText()).not.toContain("Alpha page");
  });

  it("does not let a slower earlier request for the same keyword overwrite the newer one", async () => {
    openSearch("alpha");
    await flush();
    openSearch("alpha");
    await flush();
    expect(pendingReads).toHaveLength(2);

    // The second read finishes first, then the first read lands with older data.
    pendingReads[1](pinnedPages("Alpha new"));
    await flush();
    pendingReads[0](pinnedPages("Alpha old"));
    await flush();

    expect(renderedText()).toContain("Alpha new");
    expect(renderedText()).not.toContain("Alpha old");
  });

  it("does not repaint a read that was still in flight when the panel closed", async () => {
    openSearch("alpha");
    await flush();
    closeSearch();

    pendingReads[0](pinnedPages("Alpha page"));
    await flush();

    expect(renderedText()).toBe("");
  });

  it("still renders the result when the keyword did not change", async () => {
    openSearch("alpha");
    await flush();
    pendingReads[0](pinnedPages("Alpha page"));
    await flush();

    expect(renderedText()).toContain("Alpha page");
  });

  it("cancels a debounced search when the panel closes", async () => {
    vi.useFakeTimers();
    typeInput("alpha");
    closeSearch();
    await vi.advanceTimersByTimeAsync(400);

    expect(pendingReads).toHaveLength(0);
  });

  it("does not read twice when a query is opened over a pending debounce", async () => {
    vi.useFakeTimers();
    typeInput("alpha");
    openSearch("alpha");
    await Promise.resolve();

    expect(pendingReads).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(400);
    expect(pendingReads).toHaveLength(1);
  });

  afterEach(() => {
    vi.useRealTimers();
  });
});