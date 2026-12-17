import { beforeEach, describe, expect, it } from "vitest";
import {
  addPinnedPage,
  getPinnedPagesBySession,
  loadPinnedPages,
  movePinnedPage,
} from "../src/shared/storage";
import type { PinnedPage } from "../src/shared/types";

const store: Record<string, unknown> = {};

beforeEach(() => {
  for (const key of Object.keys(store)) delete store[key];
  (globalThis as unknown as { chrome: unknown }).chrome = {
    storage: {
      local: {
        get: async (key: string) => ({ [key]: store[key] }),
        set: async (values: Record<string, unknown>) => {
          Object.assign(store, values);
        },
      },
    },
  };
});

function page(id: string, sessionId: string): PinnedPage {
  return {
    id,
    tabId: 1,
    sessionId,
    context: {
      url: `https://example.com/${id}`,
      title: id,
      pageType: "article",
      capturedAt: "2026-01-01T00:00:00.000Z",
      text: `text-${id}`,
      originalLength: 0,
    },
    note: "",
    pinnedAt: "2026-01-01T00:00:00.000Z",
  };
}

async function sessionOrder(sessionId: string): Promise<string[]> {
  return (await getPinnedPagesBySession(sessionId)).map((item) => item.id);
}

describe("movePinnedPage", () => {
  it("skips pages from other sessions when moving within a session", async () => {
    await addPinnedPage(page("a1", "A"));
    await addPinnedPage(page("b1", "B"));
    await addPinnedPage(page("a2", "A"));

    await movePinnedPage("A", "a1", 1);
    expect(await sessionOrder("A")).toEqual(["a2", "a1"]);
    expect(await sessionOrder("B")).toEqual(["b1"]);
    expect((await loadPinnedPages()).map((item) => item.id)).toEqual(["a2", "b1", "a1"]);

    await movePinnedPage("A", "a1", -1);
    expect(await sessionOrder("A")).toEqual(["a1", "a2"]);
    expect(await sessionOrder("B")).toEqual(["b1"]);
  });

  it("is a no-op at the session boundaries", async () => {
    await addPinnedPage(page("a1", "A"));
    await addPinnedPage(page("b1", "B"));
    await addPinnedPage(page("a2", "A"));

    await movePinnedPage("A", "a1", -1);
    await movePinnedPage("A", "a2", 1);
    expect(await sessionOrder("A")).toEqual(["a1", "a2"]);
    expect(await sessionOrder("B")).toEqual(["b1"]);
  });

  it("keeps the existing behaviour when the session has no interleaving", async () => {
    await addPinnedPage(page("a1", "A"));
    await addPinnedPage(page("a2", "A"));
    await addPinnedPage(page("a3", "A"));

    await movePinnedPage("A", "a2", 1);
    expect(await sessionOrder("A")).toEqual(["a1", "a3", "a2"]);
    await movePinnedPage("A", "a2", -1);
    expect(await sessionOrder("A")).toEqual(["a1", "a2", "a3"]);
  });

  it("does not move a page that belongs to another session", async () => {
    await addPinnedPage(page("a1", "A"));
    await addPinnedPage(page("a2", "A"));

    await movePinnedPage("B", "a1", 1);
    expect(await sessionOrder("A")).toEqual(["a1", "a2"]);
  });
});
