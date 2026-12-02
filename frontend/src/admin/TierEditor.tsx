import type { Media, Tier } from "../api";

type Props = {
  tiers: Tier[];
  media: Media;
  onChange: (tiers: Tier[]) => void;
  onPreviewSound: (name: string, volume: number) => void;
};

const newTier = (min: number): Tier => ({
  id: Math.random().toString(16).slice(2, 10),
  name: "Ny nivå",
  min_amount: min,
  gifs: [],
  gif_order: "cycle",
  sound: null,
  volume: 1,
  text: "{name} skänkte {amount} kr!",
  text_hidden_amount: "{name} skänkte en gåva!",
  duration_seconds: 10,
  hue_effect: "flash_green",
  twitch_message: "💚 {name} skänkte {amount} kr till bössan! Totalt: {total} kr",
});

export default function TierEditor({ tiers, media, onChange, onPreviewSound }: Props) {
  const sorted = [...tiers].sort((a, b) => a.min_amount - b.min_amount);
  const set = (id: string, patch: Partial<Tier>) => onChange(tiers.map((t) => (t.id === id ? { ...t, ...patch } : t)));
  const remove = (id: string) => onChange(tiers.filter((t) => t.id !== id));
  const add = () => onChange([...tiers, newTier((sorted.at(-1)?.min_amount ?? 0) + 500)]);

  return (
    <section className="card span3">
      <h2>Alert-nivåer</h2>
      <p className="hint">
        Den nivå med högst minsta belopp som gåvan når används. Platshållare i texter:{" "}
        <code>{"{name}"}</code> <code>{"{amount}"}</code> <code>{"{total}"}</code> <code>{"{goal}"}</code>
      </p>
      <div className="tiers">
        {sorted.map((tier) => (
          <div className="tier" key={tier.id}>
            <div className="tier-head">
              <input className="tier-name" value={tier.name} onChange={(e) => set(tier.id, { name: e.target.value })} />
              <label className="inline">
                från
                <input type="number" min={0} value={tier.min_amount}
                  onChange={(e) => set(tier.id, { min_amount: Number(e.target.value) })} />
                kr
              </label>
              <div className="spacer" />
              <button className="link danger" disabled={tiers.length <= 1}
                onClick={() => confirm(`Ta bort "${tier.name}"?`) && remove(tier.id)}>ta bort</button>
            </div>

            <div className="form">
              <label className="wide">
                Text på overlay
                <input value={tier.text} onChange={(e) => set(tier.id, { text: e.target.value })} />
              </label>
              <label className="wide">
                Text när beloppet är dolt
                <input value={tier.text_hidden_amount} onChange={(e) => set(tier.id, { text_hidden_amount: e.target.value })} />
              </label>
              <label>
                Visningstid (sekunder)
                <input type="number" min={1} max={120} value={tier.duration_seconds}
                  onChange={(e) => set(tier.id, { duration_seconds: Number(e.target.value) })} />
              </label>
              <label>
                Ljud
                <div className="row">
                  <select value={tier.sound ?? ""} onChange={(e) => set(tier.id, { sound: e.target.value || null })}>
                    <option value="">(inget ljud)</option>
                    {media.sounds.map((s) => <option key={s.name} value={s.name}>{s.name}</option>)}
                    {tier.sound && !media.sounds.some((s) => s.name === tier.sound) && (
                      <option value={tier.sound}>{tier.sound} (saknas!)</option>
                    )}
                  </select>
                  <button disabled={!tier.sound} title="Spela i den här webbläsaren"
                    onClick={() => tier.sound && onPreviewSound(tier.sound, tier.volume)}>▶</button>
                </div>
              </label>
              <label>
                Volym {Math.round(tier.volume * 100)}%
                <input type="range" min={0} max={1} step={0.05} value={tier.volume}
                  onChange={(e) => set(tier.id, { volume: Number(e.target.value) })} />
              </label>
              <label>
                Hue-effekt
                <select value={tier.hue_effect} onChange={(e) => set(tier.id, { hue_effect: e.target.value as Tier["hue_effect"] })}>
                  <option value="none">Ingen</option>
                  <option value="flash_green">Blinka grönt</option>
                  <option value="rainbow">Regnbåge</option>
                </select>
              </label>
              <label className="wide">
                Twitch-chattmeddelande (tomt = inget meddelande)
                <input value={tier.twitch_message} onChange={(e) => set(tier.id, { twitch_message: e.target.value })} />
              </label>
            </div>

            <div className="gif-picker">
              <div className="row">
                <b>Gifar</b>
                <select value={tier.gif_order} onChange={(e) => set(tier.id, { gif_order: e.target.value as Tier["gif_order"] })}>
                  <option value="cycle">i tur och ordning</option>
                  <option value="random">slumpvis</option>
                </select>
              </div>
              <div className="thumbs">
                {media.gifs.map((g) => {
                  const on = tier.gifs.includes(g.name);
                  return (
                    <button key={g.name} className={`thumb ${on ? "on" : ""}`} title={g.name}
                      onClick={() => set(tier.id, { gifs: on ? tier.gifs.filter((n) => n !== g.name) : [...tier.gifs, g.name] })}>
                      {/\.(webm|mp4)$/i.test(g.name) ? <video src={g.url} muted /> : <img src={g.url} alt={g.name} loading="lazy" />}
                    </button>
                  );
                })}
                {!media.gifs.length && <span className="muted">Ladda upp gifar under Media.</span>}
              </div>
            </div>
          </div>
        ))}
      </div>
      <button onClick={add}>+ Lägg till nivå</button>
    </section>
  );
}
