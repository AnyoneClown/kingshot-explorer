import "@fontsource-variable/onest";
import "@fontsource-variable/cormorant";
import "./styles.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";

import { App } from "./App";
import { ToastProvider } from "./components/ui";
import { LANG, t } from "./i18n";
import { applyStoredTheme } from "./theme";

applyStoredTheme();
// index.html is written in English, the default language.
document.documentElement.lang = LANG;
document.title = t("FKA — KingShot gift codes", "FKA — подарункові коди KingShot");

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <ToastProvider>
        <App />
      </ToastProvider>
    </BrowserRouter>
  </StrictMode>,
);
