// Terms of Service and Privacy Policy: open to anyone, signed in or not.
// Discord asks a bot's application page for links to both; they point here
// (https://kingshot.anyoneclown.com/terms and /privacy).
//
// The privacy text follows what the code really stores (db/models.py, docs/web.md,
// docs/ai-providers.md): change it when that changes.
import { type ReactNode, useEffect } from "react";
import { Link } from "react-router";

import { LANG, t } from "../i18n";
import { LanguageButton } from "../components/bits";
import { BrandMark, Drift, Snowfall } from "../components/Winter";

export const CONTACT = "kingshot@anyoneclown.com";
const UPDATED = { en: "9 December 2026", uk: "9 грудня 2026" };

type Doc = "terms" | "privacy";

interface Section {
  title: string;
  body: ReactNode;
}

const mail = (
  <a href={`mailto:${CONTACT}`} translate="no">
    {CONTACT}
  </a>
);

// --- Terms of Service --------------------------------------------------------------------

const TERMS_EN: Section[] = [
  {
    title: "What this is",
    body: (
      <>
        <p>
          FKA is a Discord bot for the mobile game KingShot and the web site at kingshot.anyoneclown.com (together,
          “the service”). It translates chat messages, answers questions, posts reminders and event schedules, looks up
          players and KvK data, and redeems gift codes for game accounts that members add to it. The service is run by
          one private person as a hobby project, free of charge.
        </p>
        <p>By adding the bot to a server, using its commands or signing in on the site, you accept these terms.</p>
      </>
    ),
  },
  {
    title: "Not affiliated with the game",
    body: (
      <p>
        The service is not made, endorsed or supported by Century Games or the makers of KingShot, or by Discord.
        KingShot and its names, pictures and data belong to their owners. Game data the bot shows comes from the game's
        public gift-code page and from third-party data services, and may be late or wrong.
      </p>
    ),
  },
  {
    title: "Your use",
    body: (
      <>
        <p>You agree to:</p>
        <ul>
          <li>follow Discord's Terms of Service and Community Guidelines and the game's own terms;</li>
          <li>add only game accounts that are yours or whose owner agreed to it;</li>
          <li>not use the bot to spam, harass anyone, or send content that is illegal or harmful;</li>
          <li>not try to break, overload or get around the limits of the bot, the site or its API.</li>
        </ul>
        <p>
          Server managers decide which features are on in their server, and are responsible for telling their members
          that the bot reads messages in channels where translation or chat replies are on.
        </p>
      </>
    ),
  },
  {
    title: "Gift codes and game accounts",
    body: (
      <>
        <p>
          The bot enters gift codes on the game's official redemption page with the player ID you gave it. It never asks
          for, and cannot use, your game password or log in to your account. Whether a code works is decided by the
          game: the service does not promise any reward, and is not responsible for codes that expire, run out or fail.
        </p>
        <p>
          A game account is on the list of one Discord server. The people of that server see it and its results on the
          site. Whoever added it, the managers of that server and the bot's operators can switch its codes off or remove
          it from the list. There is a limit on how many accounts one member may add and how many one server may hold.
        </p>
      </>
    ),
  },
  {
    title: "AI features",
    body: (
      <p>
        Translations and chat replies are written by AI language models. They can be wrong, incomplete or out of date. Do
        not rely on them for anything important, and check what matters.
      </p>
    ),
  },
  {
    title: "No warranty, limited liability",
    body: (
      <p>
        The service is given “as is”, without any warranty. It may stop, change or lose data at any time, with or without
        notice. As far as the law allows, the operator is not liable for any loss or damage that comes from using it or
        from not being able to use it.
      </p>
    ),
  },
  {
    title: "Ending use",
    body: (
      <p>
        You can stop using the service at any time: remove the bot from your server, or stop using its commands and the
        site. The operator may block a user or a server that breaks these terms, and may shut the service down.
      </p>
    ),
  },
  {
    title: "Changes and contact",
    body: (
      <p>
        These terms may change; the date at the top says when they last did. Using the service after a change means you
        accept the new terms. Questions: {mail}.
      </p>
    ),
  },
];

const TERMS_UK: Section[] = [
  {
    title: "Що це",
    body: (
      <>
        <p>
          FKA — це Discord-бот для мобільної гри KingShot і сайт kingshot.anyoneclown.com (разом — «сервіс»). Він
          перекладає повідомлення в чаті, відповідає на запитання, надсилає нагадування й розклад подій, шукає гравців і
          дані KvK, а також активує подарункові коди для ігрових акаунтів, які до нього додали учасники. Сервіс веде одна
          приватна особа як хобі-проєкт, безкоштовно.
        </p>
        <p>Додаючи бота на сервер, користуючись його командами або входячи на сайт, ви приймаєте ці умови.</p>
      </>
    ),
  },
  {
    title: "Не пов'язаний із грою",
    body: (
      <p>
        Сервіс не створений, не схвалений і не підтримується Century Games чи розробниками KingShot, а також Discord.
        KingShot, його назви, зображення й дані належать їхнім власникам. Ігрові дані бот бере з публічної сторінки
        подарункових кодів гри та зі сторонніх сервісів даних, тож вони можуть запізнюватися або бути неточними.
      </p>
    ),
  },
  {
    title: "Ваше користування",
    body: (
      <>
        <p>Ви погоджуєтеся:</p>
        <ul>
          <li>дотримуватися Умов користування та Правил спільноти Discord і умов самої гри;</li>
          <li>додавати лише ті ігрові акаунти, які належать вам або власник яких на це погодився;</li>
          <li>не використовувати бота для спаму, цькування чи незаконного або шкідливого вмісту;</li>
          <li>не намагатися зламати, перевантажити бота, сайт чи його API або обійти їхні обмеження.</li>
        </ul>
        <p>
          Адміністратори сервера вирішують, які функції в ньому ввімкнені, і відповідають за те, щоб учасники знали: у
          каналах з увімкненим перекладом чи відповідями в чаті бот читає повідомлення.
        </p>
      </>
    ),
  },
  {
    title: "Подарункові коди та ігрові акаунти",
    body: (
      <>
        <p>
          Бот вводить подарункові коди на офіційній сторінці активації гри з ID гравця, який ви йому дали. Він ніколи не
          просить і не може використати ваш пароль від гри чи увійти у ваш акаунт. Чи спрацює код, вирішує гра: сервіс
          не обіцяє жодних нагород і не відповідає за коди, що закінчилися, вичерпалися чи не спрацювали.
        </p>
        <p>
          Ігровий акаунт входить до списку одного Discord-сервера. Учасники цього сервера бачать його та його результати
          на сайті. Вимкнути для нього коди чи вилучити його зі списку може той, хто його додав, менеджери цього сервера
          й оператори бота. Кількість акаунтів, які може додати один учасник і які вміщує один сервер, обмежена.
        </p>
      </>
    ),
  },
  {
    title: "Функції штучного інтелекту",
    body: (
      <p>
        Переклади й відповіді в чаті пише мовна модель штучного інтелекту. Вони можуть бути хибними, неповними чи
        застарілими. Не покладайтеся на них у важливих справах і перевіряйте те, що має значення.
      </p>
    ),
  },
  {
    title: "Без гарантій, обмежена відповідальність",
    body: (
      <p>
        Сервіс надається «як є», без жодних гарантій. Він може будь-коли зупинитися, змінитися чи втратити дані, з
        попередженням або без нього. Наскільки дозволяє закон, власник не відповідає за будь-які втрати чи шкоду від
        користування сервісом або від неможливості ним скористатися.
      </p>
    ),
  },
  {
    title: "Припинення користування",
    body: (
      <p>
        Ви можете будь-коли припинити користуватися сервісом: вилучити бота зі свого сервера або перестати користуватися
        його командами й сайтом. Власник може заблокувати користувача чи сервер, що порушує ці умови, і може закрити
        сервіс.
      </p>
    ),
  },
  {
    title: "Зміни та контакт",
    body: (
      <p>
        Ці умови можуть змінюватися; дата вгорі показує останню зміну. Користуючись сервісом після зміни, ви приймаєте
        нові умови. Питання: {mail}.
      </p>
    ),
  },
];

// --- Privacy Policy ----------------------------------------------------------------------

const PRIVACY_EN: Section[] = [
  {
    title: "In short",
    body: (
      <p>
        The bot keeps what it needs to work: who used it, who is in each server it is in, the game accounts added to it,
        gift-code results, server settings and a log of translations. It does not sell data, show ads or build profiles.
        Message text is sent to an AI provider only to translate it or to answer it. You can ask for your data to be
        deleted at {mail}.
      </p>
    ),
  },
  {
    title: "What is collected",
    body: (
      <ul>
        <li>
          <b>Your Discord account</b>, when you use a command or the site: user ID, username, display name, avatar, and
          when you first and last used the bot. Signing in on the site creates this record (user ID, username and
          display name) even if the bot had never met you before.
        </li>
        <li>
          <b>Who is in each server</b> the bot is in. For every member who is not a bot, including people who never used
          the bot, it stores four things: their Discord user ID, the server's ID, whether they manage the bot there, and
          whether they have Discord's Manage Server or Administrator permission in that server. This is how the bot and
          the site know whose list you may see and who may change a server's settings. The record is deleted when the
          person leaves the server or the bot is removed from it.
        </li>
        <li>
          <b>Messages</b>, only in channels where a server manager turned on translation or chat replies, and in messages
          you ask the bot to translate or reply to. For translations the bot stores the original text, the translation,
          the languages, and the server, channel and user they came from. For chat replies it reads recent messages of the
          channel as context and does not store them.
        </li>
        <li>
          <b>Game accounts</b> added for gift codes: player ID, in-game name, kingdom, level, the in-game photo if the
          player uploaded one, who added it and in which server, and the result of every redemption attempt.
        </li>
        <li>
          <b>Power history</b>: when the bot looks a player up anyway (for /player, a gift-code account or an
          alliance import), it notes that player's power, castle level and kingdom, at most once a day. It does not ask
          the game for this on its own. Each day's note is deleted after one year.
        </li>
        <li>
          <b>Game data copies</b>: the kingdom's event calendar, KvK results and the game's rankings, as the game and
          kingshot.net publish them, so the site can show them without asking the game on every visit. A copy no one
          has asked for in 7 days is deleted.
        </li>
        <li>
          <b>Gift codes</b>: the codes are the game's own and the same for everyone. When a server manager runs a code
          again, the bot stores when that last happened for that code in that server: a time, not who did it.
        </li>
        <li>
          <b>Servers</b> the bot is in: name, icon, member count, channel names and whether the bot may post in each
          channel, the server's roles (ID, name, position, colour, whether the role can be mentioned and whether an app
          manages it), the bot's settings there, reminders created there, the event pings set up there (the channel,
          the events, how early, the role, and who set them up), and daily counts of the commands used.
        </li>
        <li>
          <b>What you ask the site to do through the bot</b>, such as adding game accounts. Each request is stored with
          who asked, your name, the server, what you submitted, the result and, while it runs, how far it is. What you
          submitted is the player IDs you sent; for a server manager it can also be the fields of the settings form, a
          reminder's text, time and channel, the kingdom and alliance chosen for an import, or the gift code to run
          again. The request is deleted 7 days after it finishes.
        </li>
        <li>
          <b>On the site</b>: signing in with Discord gives the site only your user ID and name (the “identify” scope).
          The site does not ask Discord for your servers, messages or email and cannot see them: which servers you can
          open comes from the bot's own list of members, described above. A signed session cookie keeps you signed in;
          your language, your theme and the server you opened last stay in your browser.
        </li>
      </ul>
    ),
  },
  {
    title: "Why",
    body: (
      <p>
        To run the features you use: translate, answer, remind, look up players, redeem codes and show their results; to
        show each server's list only to the people of that server; to keep the limits per member and per server and stop
        abuse; and to find and fix problems. Nothing is used for advertising.
      </p>
    ),
  },
  {
    title: "Who else receives data",
    body: (
      <ul>
        <li>
          <b>AI providers</b> (Anthropic, and NVIDIA as a fallback) receive the text of messages to translate or answer.
          They process it to return the answer.
        </li>
        <li>
          <b>The game's gift-code page</b> (Century Games) and KingShot data services receive player IDs, to redeem codes
          and look up profiles.
        </li>
        <li>
          <b>Hosting</b>: the database is on CockroachDB Cloud, the site goes through Cloudflare, and the bot runs on a
          private server of the operator.
        </li>
        <li>
          <b>Other people</b>: on the site, the people in a Discord server see the game accounts added in that server
          and their gift-code results. That server's managers also see which member added each account, the names of
          the server's channels and roles, and the server's reminders, including the Discord ID and display name of
          whoever created each one. An account that belongs to no server is seen only by whoever added it. The bot's
          operators see everything, and only they see the lists of Discord accounts, of all servers and of
          translations.
        </li>
      </ul>
    ),
  },
  {
    title: "How long it is kept",
    body: (
      <p>
        Data is kept while the service runs and the data is useful for it. When the bot leaves a server, that server's
        channels, roles and list of members are removed, and its name is kept so old records still make sense. When you
        leave a server, the record that you were in it is removed. A request the site handed to the bot is deleted 7
        days after it finishes. A player's daily power note is deleted after a year, a sent event ping after 30 days,
        and a copy of game data after 7 days without use. Ask at {mail} and your data will be deleted sooner.
      </p>
    ),
  },
  {
    title: "Your choices and rights",
    body: (
      <ul>
        <li>Don't use translation or chat replies, or ask a server manager to turn them off in a channel.</li>
        <li>
          Remove a game account you added, or switch its code redemption off, with the bot's commands or on the site
          under “My accounts”.
        </li>
        <li>
          Write to {mail} to see what is stored about you, to correct it or to delete it. Send your Discord user ID or
          player ID with the request.
        </li>
      </ul>
    ),
  },
  {
    title: "Children",
    body: (
      <p>
        The service is for people allowed to use Discord in their country (at least 13 years old). It does not knowingly
        collect more data about children than described above.
      </p>
    ),
  },
  {
    title: "Changes and contact",
    body: (
      <p>
        This policy may change; the date at the top says when it last did. Questions and requests: {mail}.
      </p>
    ),
  },
];

const PRIVACY_UK: Section[] = [
  {
    title: "Коротко",
    body: (
      <p>
        Бот зберігає те, що потрібно для роботи: хто ним користувався, хто є на кожному сервері з ботом, додані ігрові
        акаунти, результати подарункових кодів, налаштування серверів і журнал перекладів. Дані не продаються, реклами
        й профілювання немає. Текст повідомлень передається провайдеру штучного інтелекту лише для перекладу чи
        відповіді. Попросити видалити ваші дані можна на {mail}.
      </p>
    ),
  },
  {
    title: "Що збирається",
    body: (
      <ul>
        <li>
          <b>Ваш акаунт Discord</b>, коли ви користуєтеся командою чи сайтом: ID, ім'я користувача, відображуване ім'я,
          аватар і коли ви вперше й востаннє користувалися ботом. Вхід на сайт створює цей запис (ID, ім'я користувача
          й відображуване ім'я), навіть якщо бот вас раніше не зустрічав.
        </li>
        <li>
          <b>Хто є на кожному сервері</b>, де є бот. Про кожного учасника, який не є ботом, зокрема про тих, хто ніколи
          не користувався ботом, зберігаються чотири речі: його ID у Discord, ID сервера, те, чи керує він ботом на
          цьому сервері, і те, чи має він на цьому сервері право Discord «Керувати сервером» або «Адміністратор». Так
          бот і сайт знають, чий список вам можна бачити і хто може змінювати налаштування сервера. Запис видаляється,
          коли людина виходить із сервера або бота з нього вилучають.
        </li>
        <li>
          <b>Повідомлення</b> — лише в каналах, де адміністратор сервера ввімкнув переклад чи відповіді в чаті, і ті, які
          ви просите бота перекласти або на які відповісти. Для перекладів бот зберігає оригінал, переклад, мови, а також
          сервер, канал і користувача. Для відповідей у чаті він читає останні повідомлення каналу як контекст і не
          зберігає їх.
        </li>
        <li>
          <b>Ігрові акаунти</b>, додані для подарункових кодів: ID гравця, ім'я в грі, королівство, рівень, фото з гри,
          якщо гравець його завантажив, хто й на якому сервері його додав, і результат кожної спроби активації.
        </li>
        <li>
          <b>Історія могутності</b>: коли бот і так шукає гравця (для /player, акаунта для подарункових кодів або
          імпорту альянсу), він записує його могутність, рівень замку й королівство, не частіше ніж раз на день. Окремо
          він гру про це не питає. Кожен денний запис видаляється через рік.
        </li>
        <li>
          <b>Копії ігрових даних</b>: календар подій королівства, результати KvK і рейтинги гри, як їх публікують гра й
          kingshot.net, щоб сайт міг показувати їх, не звертаючись до гри щоразу. Копію, яку ніхто не відкривав 7 днів,
          видаляють.
        </li>
        <li>
          <b>Подарункові коди</b>: самі коди належать грі й однакові для всіх. Коли менеджер сервера запускає код ще
          раз, бот зберігає, коли це востаннє сталося з цим кодом на цьому сервері: час, а не те, хто це зробив.
        </li>
        <li>
          <b>Сервери</b>, де є бот: назва, іконка, кількість учасників, назви каналів і те, чи може бот писати в кожному
          з них, ролі сервера (ID, назва, позиція, колір, чи можна роль згадувати і чи керує нею застосунок),
          налаштування бота, створені там нагадування, налаштовані там сповіщення про події (канал, події, за скільки
          хвилин, роль і хто їх налаштував) і щоденна кількість використаних команд.
        </li>
        <li>
          <b>Те, що ви просите сайт зробити через бота</b>, наприклад додати ігрові акаунти. Кожен такий запит
          зберігається разом із тим, хто просив, вашим іменем, сервером, тим, що ви надіслали, результатом і, поки він
          виконується, тим, скільки вже зроблено. Надіслане: це ID гравців; для менеджера сервера це можуть бути також
          поля форми налаштувань, текст, час і канал нагадування, королівство й альянс, обрані для імпорту, або
          подарунковий код, який треба запустити ще раз. Запит видаляють через 7 днів після завершення.
        </li>
        <li>
          <b>На сайті</b>: вхід через Discord передає сайту лише ваш ID та ім'я (дозвіл «identify»). Сайт не запитує в
          Discord ваші сервери, повідомлення чи email і не бачить їх: які сервери вам відкриті, він дізнається з
          власного списку учасників бота, описаного вище. Підписаний cookie сесії тримає вас у системі; вибір мови,
          теми й сервер, який ви відкривали останнім, зберігаються у вашому браузері.
        </li>
      </ul>
    ),
  },
  {
    title: "Навіщо",
    body: (
      <p>
        Щоб працювали функції, якими ви користуєтеся: переклад, відповіді, нагадування, пошук гравців, активація кодів і
        показ результатів; щоб список кожного сервера бачили лише люди з цього сервера; щоб тримати ліміти на учасника
        й на сервер і запобігати зловживанням; щоб знаходити й виправляти проблеми. Нічого не використовується для
        реклами.
      </p>
    ),
  },
  {
    title: "Хто ще отримує дані",
    body: (
      <ul>
        <li>
          <b>Провайдери штучного інтелекту</b> (Anthropic, а як запасний — NVIDIA) отримують текст повідомлень для
          перекладу чи відповіді й обробляють його, щоб повернути результат.
        </li>
        <li>
          <b>Сторінка подарункових кодів гри</b> (Century Games) і сервіси даних KingShot отримують ID гравців, щоб
          активувати коди й знайти профілі.
        </li>
        <li>
          <b>Хостинг</b>: база даних — у CockroachDB Cloud, сайт працює через Cloudflare, бот — на приватному сервері
          власника.
        </li>
        <li>
          <b>Інші люди</b>: на сайті учасники Discord-сервера бачать ігрові акаунти, додані на цьому сервері, і
          результати подарункових кодів для них. Менеджери цього сервера бачать також, хто з учасників додав кожен
          акаунт, назви каналів і ролей сервера та нагадування сервера разом з ID у Discord і відображуваним іменем
          того, хто створив кожне з них. Акаунт, що не належить жодному серверу, бачить лише той, хто його додав.
          Оператори бота бачать усе, і лише вони бачать списки акаунтів Discord, усіх серверів і перекладів.
        </li>
      </ul>
    ),
  },
  {
    title: "Скільки зберігається",
    body: (
      <p>
        Дані зберігаються, поки працює сервіс і вони йому потрібні. Коли бот виходить із сервера, канали, ролі та
        список учасників цього сервера видаляються, а назва лишається, щоб старі записи були зрозумілими. Коли ви
        виходите із сервера, запис про те, що ви там були, видаляється. Запит, який сайт передав боту, видаляють через
        7 днів після завершення. Денний запис могутності гравця видаляють через рік, надіслане сповіщення про подію —
        через 30 днів, а копію ігрових даних — після 7 днів без використання. Напишіть на {mail} — і ваші дані буде
        видалено раніше.
      </p>
    ),
  },
  {
    title: "Ваш вибір і права",
    body: (
      <ul>
        <li>Не користуйтеся перекладом чи відповідями в чаті або попросіть адміністратора сервера вимкнути їх у каналі.</li>
        <li>
          Вилучіть доданий вами ігровий акаунт або вимкніть для нього активацію кодів командами бота чи на сайті в
          розділі «Мої акаунти».
        </li>
        <li>
          Напишіть на {mail}, щоб дізнатися, що про вас зберігається, виправити це чи видалити. Додайте до запиту свій ID
          у Discord або ID гравця.
        </li>
      </ul>
    ),
  },
  {
    title: "Діти",
    body: (
      <p>
        Сервіс призначений для тих, кому дозволено користуватися Discord у їхній країні (від 13 років). Він свідомо не
        збирає про дітей більше даних, ніж описано вище.
      </p>
    ),
  },
  {
    title: "Зміни та контакт",
    body: <p>Ця політика може змінюватися; дата вгорі показує останню зміну. Питання й запити: {mail}.</p>,
  },
];

const DOCS: Record<Doc, { title: () => string; sections: Record<"en" | "uk", Section[]> }> = {
  terms: { title: () => t("Terms of Service", "Умови користування"), sections: { en: TERMS_EN, uk: TERMS_UK } },
  privacy: { title: () => t("Privacy Policy", "Політика конфіденційності"), sections: { en: PRIVACY_EN, uk: PRIVACY_UK } },
};

export function LegalPage({ doc }: { doc: Doc }) {
  const { title, sections } = DOCS[doc];

  useEffect(() => {
    const before = document.title;
    document.title = `${title()} — FKA`;
    window.scrollTo(0, 0);
    return () => {
      document.title = before;
    };
  }, [title]);

  return (
    <main className="legal">
      <header className="legal-head sky">
        <Snowfall />
        <div className="legal-bar">
          <Link to="/" className="brand" aria-label={t("FKA, home", "FKA, на головну")}>
            <BrandMark />
            FKA
          </Link>
          <LanguageButton />
        </div>
        <div className="legal-title">
          <h1>{title()}</h1>
          <p className="legal-updated">
            {t("Last updated", "Остання зміна")}: {UPDATED[LANG]}
          </p>
        </div>
        <Drift className="legal-drift" />
      </header>
      <article className="legal-body">
        {sections[LANG].map((section) => (
          <section key={section.title}>
            <h2>{section.title}</h2>
            {section.body}
          </section>
        ))}
      </article>
      <LegalLinks />
    </main>
  );
}

/** The two links, for the foot of every page. */
export function LegalLinks() {
  return (
    <footer className="legal-links">
      <Link to="/terms">{t("Terms of Service", "Умови користування")}</Link>
      <Link to="/privacy">{t("Privacy Policy", "Політика конфіденційності")}</Link>
      <a href={`mailto:${CONTACT}`} translate="no">
        {CONTACT}
      </a>
    </footer>
  );
}
