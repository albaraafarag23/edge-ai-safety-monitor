/**
 * "Ask SiteSentry": the product page's chat. Questions go to /ask on this site (chat/ask.js), which answers about
 * SiteSentry and from the codes of practice, and says which clause each rule comes from.
 */
import { BookOpen, SendHorizontal, X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { bilingual, useLang, useText } from "../lib/i18n";

interface Citation {
  number: number;
  document: string;
  clause: string;
  heading: string;
  page: number;
  content: string;
}

export interface ChatMessage {
  role: "user" | "assistant";
  text: string;
  citations?: Citation[];
}

type Problem = "busy" | "off" | "failed";

const TEXT = bilingual(
  {
    title: "Ask SiteSentry",
    close: "Close the chat",
    hello: "Hello. Ask me how SiteSentry works, or what the safety rules say.",
    suggestions: ["How high must a guard rail be?", "Does the video leave the site?", "When is a safety vest required?", "How do you avoid false alarms?"],
    placeholder: "Type your question",
    send: "Send",
    thinking: "Looking it up…",
    clause: (n: string, page: number) => `, clause ${n}, page ${page}`,
    note: "Answers are written by AI (Google Gemini) and can be wrong: check the clause. Please don't type personal details.",
    problem: {
      busy: "Too many questions right now. Wait a minute and try again.",
      off: "The chat is switched off right now. The questions and answers near the end of this page may help.",
      failed: "That didn't work. Check your connection and try again.",
    } as Record<Problem, string>,
    retry: "Try again",
  },
  {
    title: "اسأل SiteSentry",
    close: "إغلاق المحادثة",
    hello: "أهلًا. اسألني كيف يعمل SiteSentry، أو ماذا تقول قواعد السلامة.",
    suggestions: ["ما أقل ارتفاع لحاجز الحماية؟", "هل يخرج الفيديو من الموقع؟", "متى تكون السترة العاكسة مطلوبة؟", "كيف تتجنبون الإنذارات الكاذبة؟"],
    placeholder: "اكتب سؤالك",
    send: "إرسال",
    thinking: "أبحث عن الإجابة…",
    clause: (n: string, page: number) => `، البند ${n}، صفحة ${page}`,
    note: "الإجابات يكتبها الذكاء الاصطناعي (Google Gemini) وقد تخطئ، فراجع نص البند. من فضلك لا تكتب بيانات شخصية.",
    problem: {
      busy: "الأسئلة كثيرة الآن. انتظر دقيقة ثم حاول مرة أخرى.",
      off: "المحادثة متوقفة الآن. قد تفيدك الأسئلة والإجابات قرب نهاية الصفحة.",
      failed: "لم تنجح المحاولة. تأكد من الاتصال ثم حاول مرة أخرى.",
    },
    retry: "حاول مرة أخرى",
  },
);

async function ask(messages: ChatMessage[]): Promise<ChatMessage | Problem> {
  try {
    const res = await fetch("/ask", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ messages: messages.slice(-7).map(({ role, text }) => ({ role, text })) }),
      signal: AbortSignal.timeout(30_000),
    });
    if (res.status === 429) return "busy";
    if (res.status === 503 || res.status === 404 || res.status === 405) return "off";
    if (!res.ok) return "failed";
    const data = (await res.json()) as { answer: string; citations: Citation[] };
    return { role: "assistant", text: data.answer, citations: data.citations };
  } catch {
    return "failed";
  }
}

function Answer({ message }: { message: ChatMessage }) {
  const t = useText(TEXT);
  return (
    <div className="page-in max-w-[92%]">
      <p className="leading-7 whitespace-pre-line">
        {message.text.split(/ ?(\[\d+\])/).map((part, i) =>
          /^\[\d+\]$/.test(part) ? (
            <sup key={i} className="px-0.5 text-xs font-semibold text-amber-800">
              {part.slice(1, -1)}
            </sup>
          ) : (
            part
          ),
        )}
      </p>
      {message.citations?.map((c) => (
        <details key={c.number} className="mt-2 rounded-md bg-white/80 text-sm ring-1 ring-ink/10">
          <summary className="flex min-h-11 cursor-pointer items-center gap-2 px-3 py-2">
            <BookOpen className="h-4 w-4 shrink-0 text-amber-700" aria-hidden />
            <span>
              <span className="font-semibold">
                {c.number}. <bdi>{c.document}</bdi>
              </span>
              {t.clause(c.clause, c.page)}
            </span>
          </summary>
          <div dir="ltr" lang="en" className="max-h-56 overflow-y-auto border-t border-ink/10 px-3 py-2 text-start">
            <p className="font-semibold">{c.heading}</p>
            <p className="mt-1 leading-6 whitespace-pre-line text-ink/75">{c.content}</p>
          </div>
        </details>
      ))}
    </div>
  );
}

export function Chat({ messages, setMessages, onClose }: {
  /** kept by the page, so closing the chat doesn't lose the conversation */
  messages: ChatMessage[];
  setMessages: (messages: ChatMessage[]) => void;
  onClose: () => void;
}) {
  const t = useText(TEXT);
  const { lang } = useLang();
  const [draft, setDraft] = useState("");
  const [waiting, setWaiting] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const question = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    // on a phone the keyboard would cover the suggestions, so it waits for a tap
    if (window.matchMedia("(min-width: 640px)").matches) input.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    // the latest question goes to the top, so its answer is read from the start
    question.current?.scrollIntoView({ block: "start" });
  }, [messages, waiting, problem]);

  const run = async (conversation: ChatMessage[]) => {
    setMessages(conversation);
    setProblem(null);
    setWaiting(true);
    const result = await ask(conversation);
    setWaiting(false);
    if (typeof result === "string") setProblem(result);
    else setMessages([...conversation, result]);
  };

  const send = (text: string) => {
    const question = text.trim();
    if (!question || waiting) return;
    setDraft("");
    // a question that got no answer is replaced, not kept as a second question in a row
    void run([...(messages.at(-1)?.role === "user" ? messages.slice(0, -1) : messages), { role: "user", text: question }]);
  };

  return (
    <section
      data-overlay
      role="dialog"
      aria-label={t.title}
      className="pop-in fixed inset-0 z-50 flex flex-col bg-paper font-display text-ink shadow-2xl sm:inset-auto sm:end-6 sm:bottom-6 sm:h-[min(40rem,calc(100dvh-3rem))] sm:w-[25rem] sm:overflow-hidden sm:rounded-2xl sm:ring-1 sm:ring-ink/15"
    >
      <header className="flex items-center justify-between bg-ink py-2 ps-5 pe-2 text-paper">
        <h2 className="font-serif text-2xl">{t.title}</h2>
        <button type="button" onClick={onClose} aria-label={t.close} className="grid h-11 w-11 place-items-center rounded-full hover:bg-white/10">
          <X className="h-5 w-5" aria-hidden />
        </button>
      </header>
      <div className="flex-1 space-y-5 overflow-y-auto overscroll-contain px-5 py-5" aria-live="polite">
        <p className="leading-7">{t.hello}</p>
        {messages.length === 0 && (
          <ul className="space-y-2">
            {t.suggestions.map((s) => (
              <li key={s}>
                <button
                  type="button"
                  onClick={() => send(s)}
                  className="min-h-11 w-full rounded-md bg-white px-4 py-2 text-start text-[15px] font-semibold ring-1 ring-ink/10 hover:ring-amber-600"
                >
                  {s}
                </button>
              </li>
            ))}
          </ul>
        )}
        {messages.map((m, i) =>
          m.role === "user" ? (
            <p key={i} ref={question} dir="auto" className="ms-auto scroll-mt-4 w-fit max-w-[85%] rounded-2xl bg-ink px-4 py-2 leading-6 whitespace-pre-line text-paper">
              {m.text}
            </p>
          ) : (
            <Answer key={i} message={m} />
          ),
        )}
        {waiting && <p className="animate-pulse font-serif text-lg text-ink/65 italic">{t.thinking}</p>}
        {problem && (
          <div role="alert" className="rounded-md bg-orange-100 px-4 py-3 text-sm leading-6 text-orange-900">
            <p>{t.problem[problem]}</p>
            {problem !== "off" && (
              <button type="button" onClick={() => void run(messages)} className="mt-1 min-h-11 font-semibold underline underline-offset-2">
                {t.retry}
              </button>
            )}
          </div>
        )}
      </div>
      <form
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          send(draft);
        }}
        className="border-t border-ink/10 px-4 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]"
      >
        <div className="flex items-center gap-2 rounded-full bg-white ps-4 pe-1 ring-1 ring-ink/20 focus-within:ring-2 focus-within:ring-amber-600">
          {/* 16 px text: iPhones zoom the page into smaller fields */}
          <input
            ref={input}
            dir={draft ? "auto" : lang === "ar" ? "rtl" : "ltr"}
            value={draft}
            maxLength={500}
            onChange={(e) => setDraft(e.target.value)}
            placeholder={t.placeholder}
            aria-label={t.placeholder}
            enterKeyHint="send"
            className="h-12 min-w-0 flex-1 bg-transparent text-base outline-none placeholder:text-ink/55"
          />
          <button
            type="submit"
            disabled={!draft.trim() || waiting}
            aria-label={t.send}
            className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-amber-400 text-ink hover:bg-amber-300 disabled:bg-ink/10 disabled:text-ink/40"
          >
            <SendHorizontal className="flip-rtl h-5 w-5" aria-hidden />
          </button>
        </div>
        <p className="mt-2 text-xs leading-5 text-ink/65">{t.note}</p>
      </form>
    </section>
  );
}
