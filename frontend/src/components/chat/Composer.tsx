import { ArrowUp, FileText, Paperclip, X } from "lucide-react";
import { type ClipboardEvent, type DragEvent, useLayoutEffect, useRef, useState } from "react";
import { ACCEPT, type Attachment, buildMessage, isTextFile, kb, MAX_INPUT } from "../../lib/attachments";

type Props = { disabled: boolean; placeholder: string; onSend: (text: string) => void; hero?: boolean };

const MAX_FILE = 200_000;

/** Поле ввода как у ChatGPT: растёт по тексту, скрепка и перетаскивание файлов, круглая кнопка отправки. */
export function Composer({ disabled, placeholder, onSend, hero }: Props) {
  const [text, setText] = useState("");
  const [files, setFiles] = useState<Attachment[]>([]);
  const [note, setNote] = useState<string>();
  const [drag, setDrag] = useState(false);
  const area = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);

  useLayoutEffect(() => {
    const el = area.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [text]);

  const { message, truncated } = buildMessage(text, files);
  const over = text.trim().length > MAX_INPUT;
  const canSend = !disabled && !!message && !over;

  const submit = () => {
    if (!canSend) return;
    onSend(message);
    setText("");
    setFiles([]);
    setNote(undefined);
  };

  const addFiles = async (list: FileList | File[]) => {
    setNote(undefined);
    for (const f of Array.from(list)) {
      if (!isTextFile(f)) {
        setNote(`«${f.name}» — пока принимаю только текстовые файлы: .txt, .md, .csv`);
        continue;
      }
      if (f.size > MAX_FILE) {
        setNote(`«${f.name}» слишком большой — до ${kb(MAX_FILE)}`);
        continue;
      }
      const content = (await f.text()).replace(/\r\n/g, "\n").trim();
      setFiles((x) => [...x.filter((y) => y.name !== f.name), { name: f.name, size: f.size, content }]);
    }
    area.current?.focus();
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDrag(false);
    if (!disabled && e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
  };

  const onPaste = (e: ClipboardEvent) => {
    if (e.clipboardData.files.length) {
      e.preventDefault();
      addFiles(e.clipboardData.files);
    }
  };

  const length = message.length;
  return (
    <form className={`composer${hero ? " composer--hero" : ""}${drag ? " is-drag" : ""}`}
      onSubmit={(e) => { e.preventDefault(); submit(); }}
      onDragOver={(e) => { e.preventDefault(); if (!disabled) setDrag(true); }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setDrag(false); }}
      onDrop={onDrop}>
      <div className="composer__box" onClick={() => area.current?.focus()}>
        {!!files.length && (
          <div className="composer__files">
            {files.map((f) => (
              <span key={f.name} className="file-chip" title={f.name}>
                <FileText size={15} /><span>{f.name}</span><small>{kb(f.size)}</small>
                <button type="button" className="icon-btn" aria-label={`Убрать ${f.name}`}
                  onClick={(e) => { e.stopPropagation(); setFiles((x) => x.filter((y) => y.name !== f.name)); }}><X size={13} /></button>
              </span>
            ))}
          </div>
        )}
        <textarea ref={area} value={text} rows={1} placeholder={placeholder} disabled={disabled} aria-label="Сообщение агенту"
          onChange={(e) => setText(e.target.value)} onPaste={onPaste}
          onKeyDown={(e) => {
            // Enter отправляет, Shift+Enter — новая строка
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            }
          }} />
        <div className="composer__bar">
          <button type="button" className="icon-btn composer__attach" disabled={disabled}
            onClick={(e) => { e.stopPropagation(); picker.current?.click(); }}
            aria-label="Прикрепить файл" title="Прикрепить файл с пожеланиями (.txt, .md, .csv)">
            <Paperclip size={18} />
          </button>
          <input ref={picker} type="file" accept={ACCEPT} multiple hidden
            onChange={(e) => { if (e.target.files) addFiles(e.target.files); e.target.value = ""; }} />
          {(length > MAX_INPUT * 0.8 || over) && (
            <span className={`composer__count${over ? " is-over" : ""}`}>{over ? text.trim().length : length} / {MAX_INPUT}</span>
          )}
          <button type="submit" className={`send${hero ? " send--wide" : ""}`} disabled={!canSend} aria-label="Отправить">
            {hero ? <>Найти <ArrowUp size={18} /></> : <ArrowUp size={20} />}
          </button>
        </div>
      </div>
      {(note || truncated || over) && (
        <p className="composer__note" role="status">
          {note ?? (over ? `Агент принимает до ${MAX_INPUT} символов — сократите текст` : "Файл не поместился целиком — агент увидит начало")}
        </p>
      )}
    </form>
  );
}
