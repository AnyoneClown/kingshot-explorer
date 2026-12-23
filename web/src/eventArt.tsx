// The event artwork the bot draws on its cards (images/events/<id>.png in the repository), built
// into the site as static files: hashed names, cached for good, no request to the API or the game.
// Used by the Calendar page and by the event pings on the Reminders page.

const ART: Record<string, string> = Object.fromEntries(
  Object.entries(import.meta.glob<string>("../../images/events/*.png", { eager: true, query: "?url", import: "default" })).map(([path, url]) => [
    path.slice(path.lastIndexOf("/") + 1, -".png".length),
    url,
  ]),
);

// A category's tile, in the colors of the bot's calendar card (services/calendar_card_renderer.py):
// war red, alliance blue, growth green, the rest plain. Named by category, not by state: green,
// amber and red mean a state everywhere else on the site. The whole class name carries the
// prefix: a bare "alliance" once picked up the rule of another list and pushed the picture off its tile.
const TONES: Record<string, string> = { WAR: "event-art-war", ALLIANCE: "event-art-alliance", GROWTH: "event-art-growth" };

/** The artwork's name for an event slot: `castle-battle`, `kingdom-of-power:battle` → `kingdom-of-power`, both Bear Traps → `bear-trap`. */
export function artOf(slot: string): string {
  return slot.startsWith("bear-trap-") ? "bear-trap" : slot.split(":")[0];
}

interface EventArtProps {
  /** The artwork's name (see `artOf`). */
  art: string;
  title: string;
  category?: string;
  small?: boolean;
}

/** The event's picture on a tile in its category color; its first letter when none is bundled. */
export function EventArt({ art, title, category = "SPECIAL", small = false }: EventArtProps) {
  const url = ART[art];
  return (
    <span className={["event-art", TONES[category], small && "event-art-small"].filter(Boolean).join(" ")} title={title} aria-hidden="true">
      {url ? <img src={url} alt="" loading="lazy" decoding="async" /> : <span className="event-art-letter">{title.trim().charAt(0).toUpperCase() || "?"}</span>}
    </span>
  );
}

/** Several events' pictures side by side (the events one ping announces): `most` of them, then how many more. */
export function EventArtStack({ events, small = true, most = 5 }: { events: { art: string; title: string; category?: string }[]; small?: boolean; most?: number }) {
  if (events.length === 0) return null;
  return (
    <span className="event-art-stack">
      {events.slice(0, most).map((event, index) => (
        <EventArt key={`${event.art}-${index}`} art={event.art} title={event.title} category={event.category} small={small} />
      ))}
      {events.length > most && <span className="event-art-more">+{events.length - most}</span>}
    </span>
  );
}
