import { useCallback, useEffect, useRef, useState } from "react";
import { api, formatKr, type Media, type Settings, type Status } from "../api";
import { playSound, soundUrl } from "../audio";
import { FONT_OPTIONS, UPLOADED_FONT_PREFIX } from "../fonts";
import TierEditor from "./TierEditor";
import MediaPanel from "./MediaPanel";
import IntegrationsPanel from "./IntegrationsPanel";
import "./admin.css";

const ago = (ts: number | null) => {
  if (!ts) return "aldrig";
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
  return s < 60 ? `${s} s sedan` : s < 3600 ? `${Math.round(s / 60)} min sedan` : new Date(ts * 1000).toLocaleTimeString("sv-SE");
};

export default function Admin() {
  const [status, setStatus] = useState<Status | null>(null);
  const [offline, setOffline] = useState(false);
  const [saved, setSaved] = useState<Settings | null>(null);
  const [draft, setDraft] = useState<Settings | null>(null);
  const [media, setMedia] = useState<Media>({ gifs: [], sounds: [], fonts: [] });
  const [uploadingFont, setUploadingFont] = useState(false);
  const [notice, setNotice] = useState<{ text: string; error?: boolean } | null>(null);

  const flash = useCallback((text: string, error = false) => {
    setNotice({ text, error });
    window.setTimeout(() => setNotice(null), error ? 7000 : 3000);
  }, []);

  const run = useCallback(
    async (action: () => Promise<unknown>, success?: string) => {
      try {
        await action();
        if (success) flash(success);
      } catch (e) {
        flash((e as Error).message, true);
      }
    },
    [flash],
  );

  const loadSettings = useCallback(async () => {
    const s = await api.settings();
    setSaved(s);
    setDraft(structuredClone(s));
  }, []);

  const loadMedia = useCallback(async () => setMedia(await api.media()), []);

  useEffect(() => {
    document.title = "Musikhjälpen Alert – Admin";
    run(loadSettings);
    run(loadMedia);
    let alive = true;
    const poll = async () => {
      try {
        const s = await api.status();
        if (alive) {
          setStatus(s);
          setOffline(false);
        }
      } catch {
        if (alive) setOffline(true);
      }
    };
    poll();
    const timer = window.setInterval(poll, 1500);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [run, loadSettings, loadMedia]);

  const dirty = saved && draft && JSON.stringify(saved) !== JSON.stringify(draft);

  const save = () =>
    run(async () => {
      if (!draft) return;
      // Pausing is done live via its own button, so never overwrite it from a stale draft.
      const result = await api.saveSettings({ ...draft, alerts_paused: status?.paused ?? draft.alerts_paused });
      setSaved(result);
      setDraft(structuredClone(result));
    }, "Sparat ✔");

  const update = (patch: Partial<Settings>) => setDraft((d) => (d ? { ...d, ...patch } : d));

  const uploadFont = async (file: File) => {
    setUploadingFont(true);
    await run(async () => {
      if (file.size > 25 * 1024 * 1024) throw new Error("Filen är för stor (max 25 MB)");
      const font = new FontFace("FontUploadCheck", await file.arrayBuffer());
      await font.load().catch(() => { throw new Error("Kunde inte läsa typsnittet. Kontrollera filen och försök igen."); });
      const uploaded = await api.upload("fonts", file);
      setMedia(await api.media());
      setDraft((d) => d && ({ ...d, overlay: { ...d.overlay, font_family: UPLOADED_FONT_PREFIX + uploaded.name } }));
    }, "Typsnittet uppladdat. Spara för att använda det i overlayn.");
    setUploadingFont(false);
  };

  if (!draft) {
    return <div className="admin loading">{offline ? "Kan inte nå mh-alert. Körs programmet?" : "Laddar…"}</div>;
  }

  const p = status?.poller;
  const overlayUrl = `${window.location.origin}/overlay`;

  return (
    <div className="admin">
      <header className="topbar">
        <h1>Musikhjälpen Alert</h1>
        <div className={`pill ${offline ? "bad" : p?.state === "ok" ? "live" : p?.state === "error" ? "bad" : "warn"}`}>
          {offline ? "Appen svarar inte" : p?.state === "ok" ? "Online" : p?.state === "error" ? "Problem" : "Väntar på inställningar"}
        </div>
        <div className="spacer" />
        {status && (
          <>
            <button className={status.paused ? "primary" : ""} onClick={() => run(() => api.pause(!status.paused))}>
              {status.paused ? "▶ Återuppta alerts" : "⏸ Pausa alerts"}
            </button>
            <button disabled={!status.current} onClick={() => run(api.skip)}>⏭ Hoppa över</button>
          </>
        )}
      </header>

      {notice && <div className={`notice ${notice.error ? "error" : ""}`}>{notice.text}</div>}

      <main className="grid">
        <section className="card span2">
          <h2>{p?.title || "Ingen bössa vald"}</h2>
          <div className="stats">
            <Stat label="Insamlat" value={`${formatKr(p?.amount)} kr`} />
            <Stat label="Mål" value={p?.goal ? `${formatKr(p.goal)} kr` : "–"} />
            <Stat label="Antal gåvor" value={formatKr(p?.donation_count)} />
            <Stat label="Upptäckta sedan start" value={String(p?.detected_total ?? 0)} />
            <Stat label="Senast kontrollerad" value={ago(p?.last_ok_at ?? null)} />
            <Stat label="Overlays anslutna" value={String(status?.overlays ?? 0)} warn={status?.overlays === 0} />
          </div>
          {p?.last_error && <p className="error-text">⚠ {p.last_error}{p.consecutive_errors > 1 ? ` (${p.consecutive_errors} gånger i rad)` : ""}</p>}
          <div className="sinks">
            {status &&
              Object.entries(status.sinks).map(([name, s]) => (
                <span key={name} className={`pill small ${!s.enabled ? "" : s.ok ? "good" : "warn"}`} title={s.message}>
                  {name}: {s.message}
                </span>
              ))}
          </div>
        </section>

        <section className="card">
          <h2>Nu &amp; kö</h2>
          <div className="now">{status?.current ? <>▶ {status.current.text}</> : <span className="muted">Inget visas just nu</span>}</div>
          <h3>
            Kö ({status?.queue.length ?? 0})
            {!!status?.queue.length && (
              <button className="link" onClick={() => confirm("Töm kön?") && run(api.clear, "Kön tömd")}>töm</button>
            )}
          </h3>
          <ul className="list">
            {status?.queue.slice(0, 8).map((a) => (
              <li key={a.id}>{a.name ?? draft.anonymous_name} – {formatKr(a.amount)} kr {a.is_test && <em>(test)</em>}</li>
            ))}
          </ul>
          <h3>Historik</h3>
          <ul className="list">
            {status?.history.slice(0, 10).map((a) => (
              <li key={a.id}>
                <span className={a.status === "skipped" ? "muted" : ""}>
                  {a.name ?? draft.anonymous_name} – {formatKr(a.amount)} kr {a.is_test && <em>(test)</em>}
                </span>
                <button className="link" onClick={() => run(() => api.replay(a.id), "Lagd i kön")}>spela igen</button>
              </li>
            ))}
          </ul>
        </section>

        <TestAlertCard onSend={(name, amount) => run(() => api.testAlert(name, amount), "Testalert lagd i kön")} />

        <section className="card span2">
          <h2>Bössa &amp; overlay</h2>
          <div className="form">
            <label>
              Bössans adress
              <div className="row">
                <input
                  value={draft.moneybox}
                  placeholder="https://bossan.musikhjalpen.se/min-bossa"
                  onChange={(e) => update({ moneybox: e.target.value })}
                />
                <button
                  onClick={() =>
                    run(async () => {
                      const r = await api.checkMoneybox(draft.moneybox);
                      flash(`Hittade "${r.title}" – ${formatKr(r.amount)} kr från ${r.donation_count} gåvor`);
                    })
                  }
                >
                  Kontrollera
                </button>
              </div>
            </label>
            <label>
              Kontrollera var (sekunder)
              <input type="number" min={2} step={1} value={draft.poll_interval_seconds}
                onChange={(e) => update({ poll_interval_seconds: Number(e.target.value) })} />
            </label>
            <label>
              Paus mellan alerts (sekunder)
              <input type="number" min={0} step={0.5} value={draft.cooldown_seconds}
                onChange={(e) => update({ cooldown_seconds: Number(e.target.value) })} />
            </label>
            <label>
              Namn när givaren är anonym
              <input value={draft.anonymous_name} onChange={(e) => update({ anonymous_name: e.target.value })} />
            </label>
            <label>
              Textfärg
              <input type="color" value={draft.overlay.text_color}
                onChange={(e) => update({ overlay: { ...draft.overlay, text_color: e.target.value } })} />
            </label>
            <label>
              Textstorlek (px)
              <input type="number" min={10} max={200} value={draft.overlay.font_size_px}
                onChange={(e) => update({ overlay: { ...draft.overlay, font_size_px: Number(e.target.value) } })} />
            </label>
            <label>
              Typsnitt
              <select value={draft.overlay.font_family}
                onChange={(e) => update({ overlay: { ...draft.overlay, font_family: e.target.value } })}>
                {FONT_OPTIONS.map((font) => <option key={font.value} value={font.value}>{font.label}</option>)}
                {media.fonts.map((font) => (
                  <option key={font.name} value={UPLOADED_FONT_PREFIX + font.name}>{font.name} (uppladdat)</option>
                ))}
                {!FONT_OPTIONS.some((font) => font.value === draft.overlay.font_family)
                  && !media.fonts.some((font) => UPLOADED_FONT_PREFIX + font.name === draft.overlay.font_family)
                  && <option value={draft.overlay.font_family}>{draft.overlay.font_family} (tidigare valt)</option>}
              </select>
            </label>
            <label>
              Ladda upp eget typsnitt (TTF, OTF, WOFF, WOFF2)
              <input type="file" accept=".ttf,.otf,.woff,.woff2" disabled={uploadingFont}
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (file) void uploadFont(file);
                }} />
            </label>
          </div>
          <p className="hint">
            Lägg till <code>{overlayUrl}</code> som <b>Browser Source</b> i OBS (t.ex. 1920×1080).
            Ljudet spelas i overlayns webbläsare. Aktivera <i>Control audio via OBS</i> i Browser Source för att styra ljudet i OBS.{" "}
            <button className="link" onClick={() => navigator.clipboard?.writeText(overlayUrl).then(() => flash("Kopierad"))}>kopiera</button>{" "}
            <a href="/overlay?demo" target="_blank" rel="noreferrer">förhandsvisa</a>
          </p>
        </section>

        <TierEditor
          tiers={draft.tiers}
          media={media}
          onChange={(tiers) => update({ tiers })}
          onPreviewSound={(name, volume) => run(() => playSound(soundUrl(name), volume))}
        />

        <MediaPanel media={media} onChanged={() => run(loadMedia)} run={run} />

        <IntegrationsPanel draft={draft} update={update} status={status} run={run} onReload={loadSettings} dirty={!!dirty} />

        <LogCard />
      </main>

      {dirty && (
        <div className="savebar">
          Du har osparade ändringar
          <button onClick={() => setDraft(structuredClone(saved!))}>Ångra</button>
          <button className="primary" onClick={save}>Spara</button>
        </div>
      )}
    </div>
  );
}

function Stat({ label, value, warn }: { label: string; value: string; warn?: boolean }) {
  return (
    <div className={`stat ${warn ? "warn" : ""}`}>
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}

function TestAlertCard({ onSend }: { onSend: (name: string | null, amount: number | null) => void }) {
  const [name, setName] = useState("Testa Testsson");
  const [amount, setAmount] = useState("100");
  return (
    <section className="card">
      <h2>Testa en alert</h2>
      <div className="form">
        <label>
          Namn (tomt = anonym)
          <input value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label>
          Belopp (tomt = dolt belopp)
          <input type="number" value={amount} onChange={(e) => setAmount(e.target.value)} />
        </label>
      </div>
      <div className="row">
        <button className="primary" onClick={() => onSend(name.trim() || null, amount === "" ? null : Number(amount))}>Skicka test</button>
        {[50, 200, 1000].map((n) => (
          <button key={n} onClick={() => onSend(name.trim() || null, n)}>{n} kr</button>
        ))}
      </div>
    </section>
  );
}

function LogCard() {
  const [lines, setLines] = useState<string[]>([]);
  const last = useRef(0);
  const box = useRef<HTMLPreElement>(null);

  useEffect(() => {
    let alive = true;
    const poll = async () => {
      try {
        const r = await api.logs(last.current);
        if (!alive || !r.lines.length) return;
        last.current = r.last;
        setLines((prev) => [...prev, ...r.lines].slice(-300));
      } catch {
        /* status bar shows offline */
      }
    };
    poll();
    const timer = window.setInterval(poll, 2000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    const el = box.current;
    if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 80) el.scrollTop = el.scrollHeight;
  }, [lines]);

  return (
    <section className="card span3">
      <h2>Logg</h2>
      <pre className="log" ref={box}>
        {lines.map((l, i) => (
          <div key={i} className={/ (ERROR|WARNING) /.test(l) ? "log-warn" : ""}>{l}</div>
        ))}
      </pre>
    </section>
  );
}
