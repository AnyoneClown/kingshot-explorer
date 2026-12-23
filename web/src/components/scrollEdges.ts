// Marks an element that scrolls sideways with what lies beyond its edges, so the styles can fade
// the edge that has more: `data-more-before` at the start, `data-more-after` at the end.
import { type RefObject, useEffect } from "react";

/** `watch`: anything whose change may bring other content into the element (the address, the rows). */
export function useScrollEdges(scroller: RefObject<HTMLElement | null>, watch?: unknown): void {
  useEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const mark = () => {
      const room = element.scrollWidth - element.clientWidth;
      element.toggleAttribute("data-more-before", room > 1 && element.scrollLeft > 1);
      element.toggleAttribute("data-more-after", room > 1 && element.scrollLeft < room - 1);
    };
    mark();
    element.addEventListener("scroll", mark, { passive: true });
    // Its own width (the window, a drawer) and its content's (a font that loads, another row).
    const resized = new ResizeObserver(mark);
    resized.observe(element);
    if (element.firstElementChild) resized.observe(element.firstElementChild);
    return () => {
      element.removeEventListener("scroll", mark);
      resized.disconnect();
    };
  }, [scroller, watch]);
}
