import { PanelLeftClose, SquarePen, X } from "lucide-react";
import { useState } from "react";
import type { Prefs, UpdatePrefs } from "../../hooks/usePrefs";
import { entryTitle, type Trip } from "../../hooks/useTrip";
import { AccountDialog } from "../account/AccountDialog";
import { initial, ProfileMenu } from "./ProfileMenu";

type Props = { t: Trip; prefs: Prefs; setPrefs: UpdatePrefs; onClose: () => void; onPicked: () => void };

/** Левое меню как у ChatGPT: новая поездка, список поездок, профиль внизу. По умолчанию скрыто. */
export function Sidebar({ t, prefs, setPrefs, onClose, onPicked }: Props) {
  const [profileOpen, setProfileOpen] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);
  const busy = !!t.pending;
  const go = (fn: () => void) => {
    fn();
    onPicked();
  };

  return (
    <>
      <div className="side-backdrop" onClick={onClose} aria-hidden />
      <nav className="side" aria-label="Меню">
        <div className="side__top">
          <b className="side__brand">О!дин запрос</b>
          <button type="button" className="icon-btn side__toggle" onClick={onClose} aria-label="Скрыть меню" title="Скрыть меню">
            <PanelLeftClose size={20} className="wide-menu-only" /><X size={20} className="narrow-menu-only" />
          </button>
        </div>

        <button type="button" className="side__item" onClick={() => go(t.newTrip)} disabled={busy}>
          <SquarePen size={18} /><span>Новая поездка</span>
        </button>

        <div className="side__section">
          <h3>Поездки</h3>
          <ul className="side__trips">
            {t.trips.map((x) => (
              <li key={x.id} className={x.id === t.sessionId ? "is-active" : ""}>
                <button type="button" className="side__trip" onClick={() => go(() => t.openTrip(x.id))} disabled={busy}
                  aria-current={x.id === t.sessionId ? "page" : undefined}>
                  <span>{entryTitle(x)}</span>
                  {x.subtitle && <small>{x.subtitle}</small>}
                </button>
                <button type="button" className="icon-btn side__trip-x" onClick={() => t.removeTrip(x.id)} disabled={busy}
                  aria-label={`Убрать «${entryTitle(x)}» из списка`} title="Убрать из списка"><X size={14} /></button>
              </li>
            ))}
          </ul>
        </div>

        <button type="button" className="side__profile" onClick={() => setProfileOpen((v) => !v)}
          aria-haspopup="dialog" aria-expanded={profileOpen}>
          <span className="avatar avatar--user" aria-hidden>{initial(prefs.name)}</span>
          <span className="side__profile-text">
            <b>{prefs.name.trim() || "Путешественник"}</b>
            <small>{t.me?.registered ? t.me.email : "Профиль · без аккаунта"}</small>
          </span>
        </button>
      </nav>
      {profileOpen && <ProfileMenu prefs={prefs} setPrefs={setPrefs} busy={busy} me={t.me}
        onAccount={() => { setProfileOpen(false); setAccountOpen(true); }} onLogout={t.logout}
        onForget={t.forget} onClose={() => setProfileOpen(false)} />}
      <AccountDialog t={t} open={accountOpen} onClose={() => setAccountOpen(false)} />
    </>
  );
}
