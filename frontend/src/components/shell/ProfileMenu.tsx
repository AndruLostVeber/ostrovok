import { Brain, LogIn, LogOut, Trash2, X } from "lucide-react";
import { useEffect, useRef } from "react";
import type { Prefs, UpdatePrefs } from "../../hooks/usePrefs";
import type { Me } from "../../types";

export const initial = (name: string) => (name.trim()[0] ?? "П").toUpperCase();

type Props = {
  prefs: Prefs; setPrefs: UpdatePrefs; busy: boolean; me?: Me;
  onAccount: () => void; onLogout: () => void; onForget: () => void; onClose: () => void;
};

/** Профиль: имя (его видит агент), аккаунт с долгой памятью, «Забыть меня» и «Выйти». */
export function ProfileMenu({ prefs, setPrefs, busy, me, onAccount, onLogout, onForget, onClose }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const registered = !!me?.registered;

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
          <h4>Аккаунт</h4>
          {registered ? (
            <>
              <small className="hint">{me!.email}</small>
              <button type="button" className="menu-item" onClick={onAccount}>
                <Brain size={16} /> Что агент помнит
              </button>
            </>
          ) : (
            <>
              <button type="button" className="menu-item" onClick={onAccount}>
                <LogIn size={16} /> Войти или создать аккаунт
              </button>
              <small className="hint">Без аккаунта агент помнит вас только в этом браузере</small>
            </>
          )}
        </section>

        <section className="menu-group">
          <button type="button" className="menu-item menu-item--danger" disabled={busy} onClick={() => {
            const question = registered ? "Удалить аккаунт, все поездки, заказы и предпочтения?"
              : "Удалить все ваши поездки, заказы и предпочтения?";
            if (!window.confirm(question)) return;
            onForget();
            onClose();
          }}>
            <Trash2 size={16} /> {registered ? "Удалить аккаунт" : "Забыть меня"}
          </button>
          {registered && (
            <button type="button" className="menu-item" disabled={busy} onClick={() => { onLogout(); onClose(); }}>
              <LogOut size={16} /> Выйти
            </button>
          )}
        </section>
      </div>
    </>
  );
}
