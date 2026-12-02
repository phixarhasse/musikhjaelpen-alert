import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { UPLOADED_FONT_PREFIX } from "../fonts";
import "./overlay.css";

type OverlayAlert = {
  id: number;
  text: string;
  gif_url: string | null;
  sound_url: string | null;
  volume: number;
  duration_ms: number;
  style: { text_color: string; font_size_px: number; font_family: string };
};

const DEMO: OverlayAlert = {
  id: -1,
  text: "En hjälte skänkte 100 kr!",
  gif_url: "/media/gifs/salute.gif",
  sound_url: null,
  volume: 1,
  duration_ms: 1e9,
  style: { text_color: "#F46607", font_size_px: 48, font_family: "sans-serif" },
};

const isVideo = (url: string) => /\.(webm|mp4)$/i.test(url);

export default function Overlay() {
  const demo = new URLSearchParams(window.location.search).has("demo");
  const [alert, setAlert] = useState<OverlayAlert | null>(demo ? DEMO : null);
  const [connected, setConnected] = useState(false);
  const [loadedFont, setLoadedFont] = useState<string | null>(null);
  const hideTimer = useRef<number>(undefined);

  useEffect(() => {
    if (!demo) return;
    let active = true;
    api.settings().then((settings) => {
      if (active) setAlert({ ...DEMO, style: settings.overlay });
    }).catch((error: unknown) => console.error("Kunde inte hämta overlayinställningar för förhandsvisningen", error));
    return () => { active = false; };
  }, [demo]);

  const fontFamily = alert?.style.font_family;
  useEffect(() => {
    if (!fontFamily?.startsWith(UPLOADED_FONT_PREFIX)) return;
    const name = fontFamily.slice(UPLOADED_FONT_PREFIX.length);
    const font = new FontFace("OverlayUploadedFont", `url("/media/fonts/${encodeURIComponent(name)}")`);
    let active = true;
    font.load().then(() => {
      if (active) {
        document.fonts.add(font);
        setLoadedFont(fontFamily);
      }
    }).catch((error: unknown) => console.error("Kunde inte läsa overlayns uppladdade typsnitt", error));
    return () => {
      active = false;
      document.fonts.delete(font);
    };
  }, [fontFamily]);

  useEffect(() => {
    document.body.classList.add("overlay-body");
    if (demo) return;

    let ws: WebSocket | null = null;
    let retry = 0;
    let reconnectTimer: number | undefined;
    let keepalive: number | undefined;
    let stopped = false;
    const sounds = new Set<HTMLAudioElement>();

    const stopSounds = () => {
      for (const sound of sounds) sound.pause();
      sounds.clear();
    };

    const show = (next: OverlayAlert) => {
      window.clearTimeout(hideTimer.current);
      setAlert(next);
      if (next.sound_url) {
        const sound = new Audio(next.sound_url);
        sound.volume = next.volume;
        sounds.add(sound);
        sound.onended = () => sounds.delete(sound);
        void sound.play().catch((error: unknown) => {
          if (sounds.delete(sound)) console.error("Kunde inte spela alertljudet i overlayn", error);
        });
      }
      // Safety net: hide on our own even if the server's "hide" message never arrives.
      hideTimer.current = window.setTimeout(() => setAlert(null), next.duration_ms + 1000);
    };

    const connect = () => {
      const protocol = window.location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${protocol}://${window.location.host}/ws/overlay`);
      ws.onopen = () => {
        retry = 0;
        setConnected(true);
        keepalive = window.setInterval(() => ws?.readyState === WebSocket.OPEN && ws.send("ping"), 20000);
      };
      ws.onmessage = (event) => {
        let message: { type: string; alert?: OverlayAlert; id?: number; skipped?: boolean };
        try {
          message = JSON.parse(event.data);
        } catch {
          return;
        }
        if (message.type === "alert" && message.alert) {
          show(message.alert);
        } else if (message.type === "hide") {
          if (message.skipped) stopSounds();
          setAlert((current) => (current && current.id === message.id ? null : current));
        }
      };
      ws.onclose = () => {
        setConnected(false);
        window.clearInterval(keepalive);
        if (stopped) return;
        retry = Math.min(retry + 1, 5);
        reconnectTimer = window.setTimeout(connect, retry * 1000);
      };
      ws.onerror = () => ws?.close();
    };

    connect();
    return () => {
      stopped = true;
      window.clearTimeout(reconnectTimer);
      window.clearInterval(keepalive);
      window.clearTimeout(hideTimer.current);
      stopSounds();
      ws?.close();
    };
  }, [demo]);

  return (
    <div className="overlay">
      {!connected && !demo && <div className="overlay-offline" title="Ingen kontakt med mh-alert" />}
      {alert && (
        <div className="overlay-alert" key={alert.id}>
          {alert.gif_url &&
            (isVideo(alert.gif_url) ? (
              <video src={alert.gif_url} autoPlay muted loop playsInline />
            ) : (
              <img src={alert.gif_url} alt="" />
            ))}
          <p
            style={{
              color: alert.style.text_color,
              fontSize: `${alert.style.font_size_px}px`,
              fontFamily: alert.style.font_family.startsWith(UPLOADED_FONT_PREFIX)
                ? (loadedFont === alert.style.font_family ? '"OverlayUploadedFont", sans-serif' : "sans-serif")
                : alert.style.font_family === "sans-serif" ? "sans-serif" : `${JSON.stringify(alert.style.font_family)}, sans-serif`,
            }}
          >
            {alert.text}
          </p>
        </div>
      )}
    </div>
  );
}
