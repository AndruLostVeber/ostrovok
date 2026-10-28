import { LogOut, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { Prefs, UpdatePrefs } from "../../hooks/usePrefs";

export const initial = (name: string) => (name.trim()[0] ?? "П").toUpperCase();

type Props = { prefs: Prefs; setPrefs: UpdatePrefs; busy: boolean; onForget: () => void; onClose: () => void };

/** Профиль: имя (его видит агент), «Забыть меня» и «Выйти», который заработает вместе с учётными записями. */
export function ProfileMenu({ prefs, setPrefs, busy, onForget, onClose }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const [exitNote, setExitNote] = useState(false);

  useEffect(() => {
    ref.current?.querySelector("input")?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <>
      <div className="pop-catch" onClick={onClose} aria-hidden />
      <div ref={ref} className="profile-menu" role="dialog" aria-label="Профиль">
        <header className="profile-menu__head">
          <span className="avatar avatar--user avatar--lg" aria-hidden>{initial(prefs.name)}</span>
          <b>{prefs.name.trim() || "Путешественник"}</b>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Закрыть"><X size={18} /></button>
        </header>

        <label className="field">
          <span className="field__label">Имя</span>
          <input type="text" value={prefs.name} maxLength={40} placeholder="Как к вам обращаться"
            onChange={(e) => setPrefs({ name: e.target.value })} />
          <small className="hint">Агент видит это имя и может обращаться по нему</small>
        </label>

        <section className="menu-group">
          <button type="button" className="menu-item menu-item--danger" disabled={busy} onClick={() => {
            if (!window.confirm("Удалить все ваши поездки, заказы и предпочтения?")) return;
            onForget();
            onClose();
          }}>
            <Trash2 size={16} /> Забыть меня
          </button>
          <button type="button" className="menu-item" onClick={() => setExitNote(true)}>
            <LogOut size={16} /> Выйти
          </button>
          {exitNote && <small className="hint" role="status">Учётных записей пока нет — выход появится вместе с ними</small>}
        </section>
      </div>
    </>
  );
}
