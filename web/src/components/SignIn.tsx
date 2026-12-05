// The page a visitor sees until they sign in with Discord.

// Why the last attempt did not finish: the server sends the visitor back with ?signin=<code>
// (see /auth/login and /auth/callback in api/app.py).
const REASONS: Record<string, string> = {
  unavailable: "Вхід через Discord на цьому сервері ще не налаштовано.",
  expired: "Вхід тривав довше десяти хвилин. Почніть його ще раз.",
  mismatch: "Відповідь Discord прийшла не в той браузер, де почався вхід. Почніть його ще раз у цій вкладці.",
  declined: "Ви скасували вхід на сторінці Discord.",
  discord: "Discord не підтвердив вхід. Спробуйте ще раз за хвилину.",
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
      <div className="signin-card">
        <span className="brand">
          <span className="brand-mark" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          FKA
        </span>
        <h1>Подарункові коди KingShot: кому бот їх уже активував</h1>
        <p>
          Тут видно список гравців, знайдені коди та кожну спробу активації з відповіддю гри. Щоб відкрити сайт, увійдіть
          зі своїм акаунтом Discord.
        </p>
        {reason && (
          <p className="signin-problem" role="alert">
            {reason}
          </p>
        )}
        <a className="button primary" href={`/auth/login?next=${encodeURIComponent(landing())}`}>
          Увійти через Discord
        </a>
        <p className="signin-note">
          Discord повідомить сайту лише ваш ID та ім'я. Сайт не бачить ваших серверів і повідомлень і нічого не може
          писати від вашого імені.
        </p>
      </div>
    </main>
  );
}
