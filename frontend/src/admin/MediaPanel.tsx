import { useState } from "react";
import { api, type Media } from "../api";
import { playSound } from "../audio";

type Props = {
  media: Media;
  onChanged: () => void;
  run: (action: () => Promise<unknown>, success?: string) => Promise<void>;
};

const kb = (bytes: number) => (bytes > 1e6 ? `${(bytes / 1e6).toFixed(1)} MB` : `${Math.ceil(bytes / 1e3)} kB`);

export default function MediaPanel({ media, onChanged, run }: Props) {
  const [busy, setBusy] = useState(false);

  const upload = async (kind: "gifs" | "sounds", files: FileList | null) => {
    if (!files?.length) return;
    setBusy(true);
    await run(async () => {
      for (const file of Array.from(files)) await api.upload(kind, file);
    }, "Uppladdat");
    setBusy(false);
    onChanged();
  };

  const remove = (kind: string, name: string) => {
    if (!confirm(`Radera ${name}?`)) return;
    run(() => api.deleteMedia(kind, name), "Raderad").then(onChanged);
  };

  return (
    <section className="card span3">
      <h2>Media</h2>
      <div className="media-cols">
        <div>
          <h3>
            Gifar / bilder / video
            <label className="upload">
              {busy ? "Laddar upp…" : "+ Ladda upp"}
              <input type="file" multiple accept=".gif,.webp,.png,.apng,.jpg,.jpeg,.webm,.mp4"
                onChange={(e) => { upload("gifs", e.target.files); e.target.value = ""; }} />
            </label>
          </h3>
          <div className="media-grid">
            {media.gifs.map((g) => (
              <figure key={g.name}>
                {/\.(webm|mp4)$/i.test(g.name) ? <video src={g.url} muted loop autoPlay /> : <img src={g.url} alt={g.name} loading="lazy" />}
                <figcaption>
                  <span title={g.name}>{g.name}</span>
                  <button className="link danger" onClick={() => remove("gifs", g.name)}>×</button>
                </figcaption>
              </figure>
            ))}
          </div>
        </div>
        <div>
          <h3>
            Ljud
            <label className="upload">
              {busy ? "Laddar upp…" : "+ Ladda upp"}
              <input type="file" multiple accept=".mp3,.wav,.ogg"
                onChange={(e) => { upload("sounds", e.target.files); e.target.value = ""; }} />
            </label>
          </h3>
          <ul className="list">
            {media.sounds.map((s) => (
              <li key={s.name}>
                <span>{s.name} <span className="muted">({kb(s.size)})</span></span>
                <span>
                  <button className="link" onClick={() => run(() => playSound(s.url, 1))}>▶ spela här</button>
                  <button className="link danger" onClick={() => remove("sounds", s.name)}>radera</button>
                </span>
              </li>
            ))}
            {!media.sounds.length && <li className="muted">Inga ljud uppladdade än (mp3, wav, ogg).</li>}
          </ul>
        </div>
      </div>
    </section>
  );
}
