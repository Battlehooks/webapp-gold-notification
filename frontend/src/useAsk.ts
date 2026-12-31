import { useCallback, useState } from "react";
import { ApiError, insight } from "./api";

export interface AskMessage {
  role: "user" | "ai";
  text: string;
}

function retryHint(retryAfter: number | null): string {
  if (retryAfter === null) return "Try again in a few minutes.";
  if (retryAfter < 60) return "Try again in a minute.";
  const minutes = Math.ceil(retryAfter / 60);
  if (minutes < 60) {
    return minutes === 1 ? "Try again in about a minute." : `Try again in about ${minutes} minutes.`;
  }
  const hours = Math.ceil(retryAfter / 3600);
  return hours === 1 ? "Try again in about an hour." : `Try again in about ${hours} hours.`;
}

// Same key the old Chat page used, so an existing conversation keeps its
// server-side history in insight's chat_history.
const CHAT_ID_KEY = "gold-notification-web-chat-id";

function chatId(): string {
  let id: string | null = null;
  try {
    id = localStorage.getItem(CHAT_ID_KEY);
    if (!id) {
      id = `web-${crypto.randomUUID()}`;
      localStorage.setItem(CHAT_ID_KEY, id);
    }
  } catch {
    id ??= `web-${crypto.randomUUID()}`;
  }
  return id;
}

export interface Ask {
  msgs: AskMessage[];
  pending: boolean;
  ask: (question: string) => void;
}

/** `getContext` supplies the per-turn holdings text sent alongside the question. */
export function useAsk(getContext: () => string, signedIn: boolean): Ask {
  const [privateChatId] = useState(() => signedIn ? `web-${crypto.randomUUID()}` : null);
  const [msgs, setMsgs] = useState<AskMessage[]>([]);
  const [pending, setPending] = useState(false);

  const ask = useCallback(
    (question: string) => {
      const q = question.trim();
      if (!q || pending) return;
      setMsgs((m) => [...m, { role: "user", text: q }]);
      setPending(true);
      insight
        .chat(privateChatId ?? chatId(), q, getContext())
        .then((res) => setMsgs((m) => [...m, { role: "ai", text: res.reply.trim() }]))
        .catch((err: unknown) => {
          const text = err instanceof ApiError && err.status === 429
            ? `The chat has reached its question limit for now. ${retryHint(err.retryAfter)}`
            : "I couldn't reach the insight service just now. Try again in a moment.";
          setMsgs((m) => [...m, { role: "ai", text }]);
        })
        .finally(() => setPending(false));
    },
    [pending, getContext, privateChatId]
  );

  return { msgs, pending, ask };
}
