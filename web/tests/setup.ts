// What the pages use of a browser and jsdom does not have.
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

localStorage.setItem("kingshot-web-lang", "en");
vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
vi.stubGlobal("matchMedia", (media: string) => ({ matches: false, media, addEventListener() {}, removeEventListener() {} }));
vi.stubGlobal("scrollTo", () => undefined);
Element.prototype.scrollIntoView = () => undefined;
Element.prototype.scrollBy = () => undefined;
HTMLDialogElement.prototype.showModal = function () {
  this.setAttribute("open", "");
};
HTMLDialogElement.prototype.close = function () {
  this.removeAttribute("open");
};

afterEach(() => cleanup());
