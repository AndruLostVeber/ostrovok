// Вложения уходят в агента текстом внутри сообщения: отдельного API файлов нет.
// Gateway и гварды принимают до 2000 символов (GUARDS_MAX_INPUT), поэтому файлы обрезаются под остаток.
export const MAX_INPUT = 2000;
export const ACCEPT = ".txt,.md,.csv,.tsv,.json,text/plain,text/markdown,text/csv";

export interface Attachment { name: string; size: number; content: string }

const TEXT_EXT = /\.(txt|md|csv|tsv|json)$/i;
const FILE_RE = /(?:^|\n\n)\[файл: ([^\]\n]+)\]\n/;

export const isTextFile = (f: File) => f.type.startsWith("text/") || f.type === "application/json" || TEXT_EXT.test(f.name);

const header = (name: string) => `[файл: ${name}]\n`;

/** Текст и файлы одним сообщением; файлам достаётся то, что осталось от лимита. */
export function buildMessage(text: string, files: Attachment[]): { message: string; truncated: boolean } {
  const body = text.trim();
  let left = MAX_INPUT - body.length;
  let truncated = false;
  const parts = body ? [body] : [];
  for (const f of files) {
    const room = left - (parts.length ? 2 : 0) - header(f.name).length;
    if (room < 40) {
      truncated = true;
      break;
    }
    const content = f.content.length > room ? `${f.content.slice(0, room - 1)}…` : f.content;
    truncated ||= content !== f.content;
    parts.push(header(f.name) + content);
    left -= (parts.length > 1 ? 2 : 0) + header(f.name).length + content.length;
  }
  return { message: parts.join("\n\n"), truncated };
}

/** Обратная операция для показа: текст пузыря и вложения отдельными карточками. */
export function splitMessage(text: string): { body: string; files: { name: string; content: string }[] } {
  const parts = text.split(FILE_RE);
  const files = [];
  for (let i = 1; i < parts.length; i += 2) files.push({ name: parts[i], content: (parts[i + 1] ?? "").trim() });
  return { body: parts[0].trim(), files };
}

export const kb = (bytes: number) => (bytes < 1024 ? `${bytes} Б` : `${Math.round(bytes / 1024)} КБ`);
