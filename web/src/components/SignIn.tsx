// The page a visitor sees until they sign in with Discord.
import { t } from "../i18n";
import { LegalLinks } from "../pages/Legal";
import { LanguageButton } from "./bits";

// Why the last attempt did not finish: the server sends the visitor back with ?signin=<code>
// (see /auth/login and /auth/callback in api/app.py).
const REASONS: Record<string, string> = {
  unavailable: t(
    "Sign-in with Discord isn't set up on this server yet.",
    "Вхід через Discord на цьому сервері ще не налаштовано.",
  ),
  expired: t("Sign-in took longer than ten minutes. Start it again.", "Вхід тривав довше десяти хвилин. Почніть його ще раз."),
  mismatch: t(
    "Discord's answer came to a different browser than the one that started the sign-in. Start it again in this tab.",
    "Відповідь Discord прийшла не в той браузер, де почався вхід. Почніть його ще раз у цій вкладці.",
  ),
  declined: t("You cancelled the sign-in on Discord's page.", "Ви скасували вхід на сторінці Discord."),
  discord: t(
    "Discord didn't confirm the sign-in. Try again in a minute.",
    "Discord не підтвердив вхід. Спробуйте ще раз за хвилину.",
  ),
  unknown: t(
    "The site is for people who use the bot. Use any of its commands in your Discord server, then sign in again.",
    "Сайт для тих, хто користується ботом. Скористайтеся будь-якою його командою у своєму Discord-сервері й увійдіть ще раз.",
  ),
  refused: t("This Discord account can't use the site.", "Цей Discord-акаунт не може користуватися сайтом."),
  busy: t(
    "The site couldn't check your account right now. Try again in a minute.",
    "Сайт зараз не зміг перевірити ваш акаунт. Спробуйте ще раз за хвилину.",
  ),
};

/** Where to land after sign-in: the page the visitor was on, without the failure code. */
function landing(): string {
  const params = new URLSearchParams(window.location.search);
  params.delete("signin");
  const query = params.toString();
  return `${window.location.pathname}${query ? `?${query}` : ""}`;
}

export function SignIn() {
  const reason = REASONS[new URLSearchParams(window.location.search).get("signin") ?? ""];

  return (
    <main className="signin">
      <div className="signin-language">
        <LanguageButton />
      </div>
      <div className="signin-card">
        <span className="brand">
          <span className="brand-mark" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          FKA
        </span>
        <h1>
          {t(
            "KingShot gift codes: see who the bot has redeemed them for",
            "Подарункові коди KingShot: кому бот їх уже активував",
          )}
        </h1>
        <p>
          {t(
            "Here you can see the player list, the codes the bot found and every redemption attempt with the game's answer. To open the site, sign in with your Discord account.",
            "Тут видно список гравців, знайдені коди та кожну спробу активації з відповіддю гри. Щоб відкрити сайт, увійдіть зі своїм акаунтом Discord.",
          )}
        </p>
        {reason && (
          <p className="signin-problem" role="alert">
            {reason}
          </p>
        )}
        <a className="button primary" href={`/auth/login?next=${encodeURIComponent(landing())}`}>
          {t("Sign in with Discord", "Увійти через Discord")}
        </a>
        <p className="signin-note">
          {t(
            "Discord tells the site only your ID and name. The site can't see your servers or messages and can't post anything on your behalf.",
            "Discord повідомить сайту лише ваш ID та ім'я. Сайт не бачить ваших серверів і повідомлень і нічого не може писати від вашого імені.",
          )}
        </p>
        <LegalLinks />
      </div>
    </main>
  );
}
