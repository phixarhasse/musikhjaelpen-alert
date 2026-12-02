import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import Overlay from "./overlay/Overlay";
import Admin from "./admin/Admin";

const isOverlay = window.location.pathname.startsWith("/overlay");
if (isOverlay) document.body.classList.add("overlay-body");

createRoot(document.getElementById("root")!).render(
  <StrictMode>{isOverlay ? <Overlay /> : <Admin />}</StrictMode>,
);
