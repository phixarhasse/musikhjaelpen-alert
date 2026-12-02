import { useState } from "react";
import { api, type Settings, type Status } from "../api";

type Props = {
  draft: Settings;
  update: (patch: Partial<Settings>) => void;
  status: Status | null;
  run: (action: () => Promise<unknown>, success?: string) => Promise<void>;
  onReload: () => Promise<void>;
  dirty: boolean;
};

export default function IntegrationsPanel({ draft, update, status, run, onReload, dirty }: Props) {
  const [bridges, setBridges] = useState<string[]>([]);
  const tw = draft.twitch;
  const hue = draft.hue;
  const setTw = (patch: Partial<Settings["twitch"]>) => update({ twitch: { ...tw, ...patch } });
  const setHue = (patch: Partial<Settings["hue"]>) => update({ hue: { ...hue, ...patch } });

  return (
    <>
      <section className="card">
        <h2>Twitch-chatt</h2>
        <label className="check">
          <input type="checkbox" checked={tw.enabled} onChange={(e) => setTw({ enabled: e.target.checked })} />
          Skicka chattmeddelande vid donation
        </label>
        <div className="form">
          <label>
            Kanal
            <input value={tw.channel} placeholder="minkanal" onChange={(e) => setTw({ channel: e.target.value })} />
          </label>
          <label>
            Bot-/användarnamn
            <input value={tw.nick} onChange={(e) => setTw({ nick: e.target.value })} />
          </label>
          <label className="wide">
            OAuth-token (chat:edit)
            <input type="password" value={tw.token} placeholder="oauth:…" onChange={(e) => setTw({ token: e.target.value })} />
          </label>
        </div>
        <p className="hint">Status: {status?.sinks.twitch?.message ?? "–"}</p>
        <button disabled={dirty || !tw.enabled} title={dirty ? "Spara först" : ""}
          onClick={() => run(api.twitchTest, "Testmeddelande köat")}>Skicka testmeddelande</button>
      </section>

      <section className="card">
        <h2>Philips Hue</h2>
        <label className="check">
          <input type="checkbox" checked={hue.enabled} onChange={(e) => setHue({ enabled: e.target.checked })} />
          Ljuseffekter vid donation
        </label>
        <div className="form">
          <label className="wide">
            Bryggans IP-adress
            <div className="row">
              <input value={hue.bridge_ip} placeholder="192.168.1.x" list="hue-bridges"
                onChange={(e) => setHue({ bridge_ip: e.target.value })} />
              <datalist id="hue-bridges">{bridges.map((b) => <option key={b} value={b} />)}</datalist>
              <button onClick={() => run(async () => {
                const r = await api.hueDiscover();
                setBridges(r.bridges);
                if (r.bridges[0] && !hue.bridge_ip) setHue({ bridge_ip: r.bridges[0] });
              }, "Sökning klar")}>Sök</button>
            </div>
          </label>
          <label>
            Effekt efter alert
            <select value={hue.restore_effect} onChange={(e) => setHue({ restore_effect: e.target.value })}>
              <option value="prism">Prism</option>
              <option value="candle">Levande ljus</option>
              <option value="fire">Brasa</option>
              <option value="sparkle">Gnistor</option>
              <option value="no_effect">Ingen (lämna som det är)</option>
            </select>
          </label>
          <label>
            App-nyckel
            <input type="password" value={hue.app_key} placeholder="(parkoppla)" onChange={(e) => setHue({ app_key: e.target.value })} />
          </label>
        </div>
        <p className="hint">
          Parkoppla: tryck på den runda knappen på bryggan och klicka sedan på <b>Parkoppla</b> inom 30 sekunder.
          <br />Status: {status?.sinks.hue?.message ?? "–"}
        </p>
        <div className="row">
          <button disabled={!hue.bridge_ip || dirty} title={dirty ? "Spara först" : ""}
            onClick={() => run(async () => { await api.huePair(hue.bridge_ip); await onReload(); }, "Parkopplad ✔")}>Parkoppla</button>
          <button disabled={dirty || !hue.enabled} onClick={() => run(() => api.hueTest("flash_green"), "Testar…")}>Testa grönt</button>
          <button disabled={dirty || !hue.enabled} onClick={() => run(() => api.hueTest("rainbow"), "Testar…")}>Testa regnbåge</button>
        </div>
      </section>
    </>
  );
}
