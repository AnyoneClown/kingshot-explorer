import { Component, type ReactNode } from "react";

import { t } from "../i18n";
import { Empty } from "./bits";
import { Button } from "./ui";

const RELOADED = "kingshot-web-reloaded-at";
const ONCE_IN_MS = 60_000;

/**
 * Loads the file of a page. After an update of the site the files of the version on screen are
 * gone, so opening a page that was not loaded yet fails: the new version is loaded instead,
 * once. With no connection it fails, and <PageBoundary> says so.
 */
export async function openPage<Module>(load: () => Promise<Module>): Promise<Module> {
  try {
    return await load();
  } catch (error) {
    if (reloadedLately() || !(await siteAnswers())) throw error;
    try {
      sessionStorage.setItem(RELOADED, String(Date.now()));
    } catch {
      throw error; // Without a memory of it the page could reload for ever.
    }
    window.location.reload();
    return new Promise(() => undefined); // The page is going away.
  }
}

function reloadedLately(): boolean {
  try {
    return Date.now() - Number(sessionStorage.getItem(RELOADED) ?? 0) < ONCE_IN_MS;
  } catch {
    return true;
  }
}

async function siteAnswers(): Promise<boolean> {
  try {
    return (await fetch("/healthz", { cache: "no-store" })).ok;
  } catch {
    return false;
  }
}

/** Instead of a page that could not be shown. */
export function Broken() {
  return (
    <main className="page">
      <Empty
        title={t("This page could not be shown", "Не вдалося показати цю сторінку")}
        actions={
          <Button variant="primary" onClick={() => window.location.reload()}>
            {t("Reload the page", "Оновити сторінку")}
          </Button>
        }
      >
        {t(
          "The connection may be gone, or something went wrong on the page. Nothing you saved is lost.",
          "Можливо, зник інтернет або на сторінці сталася помилка. Усе, що ви зберегли, на місці.",
        )}
      </Empty>
    </main>
  );
}

/** Keeps the frame and its menu when a page fails; another address (`at`) starts anew. */
export class PageBoundary extends Component<{ at: string; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true };
  }

  componentDidUpdate(before: { at: string }): void {
    if (this.state.failed && before.at !== this.props.at) this.setState({ failed: false });
  }

  render(): ReactNode {
    return this.state.failed ? <Broken /> : this.props.children;
  }
}
