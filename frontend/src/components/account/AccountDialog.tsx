import { LogIn, LogOut, X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import type { Trip } from "../../hooks/useTrip";
import { ORIGINS, plural } from "../../lib/format";
import type { Profile } from "../../types";

const BUDGET = { low: "экономно", mid: "средне", high: "с комфортом" };
const VISAS: Record<string, string> = { schengen: "шенген", us: "США", uk: "Великобритания" };

/** Строки «что агент помнит» в порядке, в котором их читает человек. */
export function profileRows(p: Profile): [string, string][] {
  const rows: [string, string][] = [];
  if (p.origin_city) rows.push(["Город вылета", ORIGINS.find((o) => o.id === p.origin_city)?.name ?? p.origin_city]);
  if (p.adults) rows.push(["Взрослых", String(p.adults)]);
  if (p.children_ages?.length) {
    rows.push(["Дети", `${p.children_ages.join(", ")} ${plural(p.children_ages[p.children_ages.length - 1], "год", "года", "лет")}`]);
  }
  if (p.pets) rows.push(["Питомец", "едет с вами"]);
  if (p.budget_level) rows.push(["Бюджет", BUDGET[p.budget_level]]);
  if (p.visas?.length) rows.push(["Визы", p.visas.map((v) => VISAS[v] ?? v).join(", ")]);
  if (p.interests?.length) rows.push(["Интересы", p.interests.join(", ")]);
  if (p.disliked_countries?.length) rows.push(["Не предлагать", p.disliked_countries.join(", ")]);
  return rows;
}

function Memory({ profile }: { profile: Profile | null | undefined }) {
  if (profile === null) return <p className="account__note">Память сейчас недоступна, профиль покажем позже.</p>;
  const rows = profile ? profileRows(profile) : [];
  if (!rows.length) {
    return <p className="account__note">Пока пусто. Агент запоминает предпочтения после первой оформленной поездки.</p>;
  }
  return (
    <dl className="account__memory">
      {rows.map(([k, v]) => (
        <div key={k}><dt>{k}</dt><dd>{v}</dd></div>
      ))}
    </dl>
  );
}

export function AccountDialog({ t, open, onClose }: { t: Trip; open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [mode, setMode] = useState<"login" | "register">("register");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [notice, setNotice] = useState<string>();

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      setNotice(undefined);
      setError(undefined);
      dialog.showModal();
      t.refreshMe();
    }
    if (!open && dialog.open) dialog.close();
  }, [open]);

  useEffect(() => { setError(undefined); }, [mode]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      if (mode === "register") {
        await t.register(email, password);
        setNotice("Аккаунт создан. Поездки этого браузера уже в нём.");
      } else {
        const result = await t.login(email, password);
        const moved = result.merged_sessions ?? 0;
        setNotice(moved ? `Вы вошли. Перенесли в аккаунт ${moved} ${plural(moved, "поездку", "поездки", "поездок")} из этого браузера.` : "Вы вошли.");
      }
      setPassword("");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const me = t.me;
  return (
    <dialog ref={ref} className="account" onClose={onClose} onCancel={onClose} aria-labelledby="account-title">
      <div className="account__head">
        <h2 id="account-title">{me?.registered ? "Ваш аккаунт" : "Сохранить предпочтения"}</h2>
        <button type="button" className="icon-btn" onClick={onClose} aria-label="Закрыть"><X size={18} /></button>
      </div>

      {notice && <p className="account__ok" role="status">{notice}</p>}

      {me?.registered ? (
        <>
          <p className="account__email">{me.email}</p>
          <h3 className="account__sub">Что агент помнит</h3>
          <Memory profile={me.profile} />
          <div className="account__actions">
            <button type="button" className="btn btn--secondary" disabled={!!t.pending}
              onClick={() => { setNotice(undefined); t.logout(); }}>
              <LogOut size={16} /> Выйти
            </button>
            <button type="button" className="btn btn--ghost account__danger" disabled={!!t.pending} onClick={() => {
              if (window.confirm("Удалить аккаунт, все поездки, заказы и предпочтения?")) { setNotice(undefined); t.forget(); }
            }}>Удалить аккаунт</button>
          </div>
        </>
      ) : (
        <>
          <p className="account__note">
            Без входа агент помнит вас только в этом браузере. С аккаунтом город вылета, состав поездки, бюджет
            и отказы от стран сохранятся на любом устройстве. Текущие поездки перейдут в аккаунт.
          </p>
          <div className="account__tabs" role="tablist">
            <button type="button" role="tab" aria-selected={mode === "register"} className={mode === "register" ? "is-on" : ""}
              onClick={() => setMode("register")}>Регистрация</button>
            <button type="button" role="tab" aria-selected={mode === "login"} className={mode === "login" ? "is-on" : ""}
              onClick={() => setMode("login")}>Вход</button>
          </div>
          <form className="account__form" onSubmit={submit}>
            <label className="field">
              <span className="field__label">Email</span>
              <input type="email" required autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} />
            </label>
            <label className="field">
              <span className="field__label">Пароль{mode === "register" && <em>не короче 8 символов</em>}</span>
              <input type="password" required minLength={mode === "register" ? 8 : 1} maxLength={128}
                autoComplete={mode === "register" ? "new-password" : "current-password"}
                value={password} onChange={(e) => setPassword(e.target.value)} />
            </label>
            {error && <p className="account__error" role="alert">{error}</p>}
            <button type="submit" className="btn btn--primary" disabled={busy}>
              <LogIn size={16} /> {mode === "register" ? "Создать аккаунт" : "Войти"}
            </button>
          </form>
          {me && (
            <>
              <h3 className="account__sub">Что агент помнит в этом браузере</h3>
              <Memory profile={me.profile} />
              <button type="button" className="btn btn--ghost account__danger" disabled={!!t.pending} onClick={() => {
                if (window.confirm("Удалить все ваши поездки, заказы и предпочтения?")) { setNotice(undefined); t.forget(); }
              }}>Забыть меня</button>
            </>
          )}
        </>
      )}
    </dialog>
  );
}
