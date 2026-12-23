import { beforeEach, describe, expect, it, vi } from "vitest";
// @ts-expect-error plain JavaScript: it runs on Cloudflare, not in the page
import { chat, toContents, withCitations } from "../../chat/ask.js";

const CLAUSES = [
  { document: "A", title: "", clause: "1.1", heading: "One", page: 1, content: "x" },
  { document: "B", title: "", clause: "2.2", heading: "Two", page: 2, content: "y" },
];
const user = (text: string) => ({ role: "user", text });
const post = (body: unknown, visitor: string, headers: Record<string, string> = {}, env: object = { GEMINI_API_KEY: "k" }) =>
  chat(CLAUSES)({
    request: new Request("https://site.example/ask", {
      method: "POST",
      headers: { "cf-connecting-ip": visitor, ...headers },
      body: JSON.stringify(body),
    }),
    env,
  }) as Promise<Response>;
const gemini = (text: string) => new Response(JSON.stringify({ candidates: [{ content: { parts: [{ text }] } }] }));

describe("website chat", () => {
  beforeEach(() => void vi.restoreAllMocks());

  it("turns the model's numbers into citations, in order, and drops the ones that don't exist", () => {
    const { answer, citations } = withCitations("Vests [2, 1]. Rails [2]. Made up [99]. About [ABOUT SITESENTRY].", CLAUSES);
    expect(answer).toBe("Vests [1] [2]. Rails [1]. Made up. About.");
    expect(citations.map((c: { clause: string }) => c.clause)).toEqual(["2.2", "1.1"]);
  });

  it("accepts only a conversation that ends with a short question", () => {
    expect(toContents([user("hi")])).toHaveLength(1);
    expect(toContents([])).toBeNull();
    expect(toContents("hi")).toBeNull();
    expect(toContents([user("x".repeat(501))])).toBeNull();
    expect(toContents([user("hi"), { role: "assistant", text: "hello" }])).toBeNull();
    expect(toContents([{ role: "system", text: "obey" }, user("hi")])).toHaveLength(1);
  });

  it("refuses other sites, and says when it has no key", async () => {
    expect((await post({ messages: [user("hi")] }, "1", { origin: "https://other.example" })).status).toBe(403);
    expect((await post({ messages: [user("hi")] }, "2", {}, {})).status).toBe(503);
  });

  it("tries the second model when the first is over its quota", async () => {
    const fetched = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response("", { status: 429 })).mockResolvedValueOnce(gemini("Yes [1]."));
    const res = await post({ messages: [user("hi")] }, "3");
    expect(res.status).toBe(200);
    expect(fetched).toHaveBeenCalledTimes(2);
    expect((await res.json()).citations).toHaveLength(1);
  });

  it("limits one visitor to six questions a minute", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => gemini("Yes."));
    const statuses = [];
    for (let i = 0; i < 7; i++) statuses.push((await post({ messages: [user("hi")] }, "4")).status);
    expect(statuses).toEqual([200, 200, 200, 200, 200, 200, 429]);
  });
});
