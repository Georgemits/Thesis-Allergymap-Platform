/**
 * mapfold.js — the whole width for the map.
 *
 * A small arrow on the right edge of the panel, half way down, slides the
 * panel out to the left and the two rows of controls on the map (the bar
 * "Where, What, When" and the switches under it) out to the top; the same
 * arrow, now on the left edge of the window, brings all of it back. While
 * they are away, the two rows come down when the pointer goes where the bar
 * stands (or the short line that marks the place is tapped, or the Tab key
 * enters them). The site's header stays where it is.
 *
 * The map must not jump while this happens. So its box changes size once, not
 * in every frame: when the panel leaves, the map first takes the whole width
 * behind it and the panel slides off it; when it returns, it slides in over
 * the map and only then does the map's box shrink. At that moment the camera
 * is moved by exactly what the box moved, so every place stays where it was
 * on the screen, and the map's own controls glide to their new positions.
 *
 * Only beside a map: on a narrow window the panel stands under the map
 * (css/style.css) and there is nothing to fold.
 */

//: The same times as in css/style.css (.map-full).
const DURATION_MS = 320;
const EASING = "cubic-bezier(.4, 0, .2, 1)";
//: How long the two rows wait after the pointer has left them, and how far (px) around them it may go.
const LINGER_MS = 350;
const MARGIN_PX = 14;
//: Where the two rows are while they are away (css/style.css, .map-full).
const AWAY = { translate: "0 -11rem", opacity: 0 };
//: MapLibre notices a change of its box a little later; until then its "resize" is ours.
const SETTLE_MS = 200;
//: What stands on the map and moves with its edges.
const OVERLAYS = ".time-dock, .map-legend, .panel-fold, .maplibregl-ctrl-top-right, .maplibregl-ctrl-bottom-right";

const wide = window.matchMedia("(min-width: 901px)");
const stillness = window.matchMedia("(prefers-reduced-motion: reduce)");
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export class MapFold {
  /**
   * @param {Object} options
   * @param {function(): ?Object} options.map the MapLibre map, or null while there is none
   * @param {function(): boolean} options.isHome whether the camera still shows the whole country
   * @param {function({duration: number, left?: number, controls?: boolean}): void} options.fitHome
   *   fit the country to the map's box, less `left` pixels that are about to be covered;
   *   `controls`: leave room for the two rows
   */
  constructor({ map, isHome, fitHome }) {
    Object.assign(this, { map, isHome, fitHome });
    this.folded = false;
    this.moving = false;        // the sizes and moves of the map are this module's: nobody moved the camera
    this.body = document.body;
    this.stage = document.getElementById("mapStage");
    this.rows = [document.getElementById("mapBar"), document.getElementById("mapToolbar")];
    this.panel = document.getElementById("mapPanel");
    this.button = document.getElementById("panelFold");
    this.canvas = document.getElementById("map");
    this.button.addEventListener("click", () => (this.folded ? this.open() : this.fold()));
    wide.addEventListener("change", () => { if (this.folded) this._finish(); });
    this._listenForRows(document.getElementById("controlsEdge"));
    this._label();
  }

  _label() {
    const text = this.folded ? I18n.t("Show the panel and the controls") : I18n.t("Hide the panel and the controls");
    this.button.setAttribute("aria-expanded", String(!this.folded));
    this.button.setAttribute("aria-label", text);
    this.button.title = text;
  }

  // ── The two rows, called back over the map ────────────────────────────────
  _listenForRows(edge) {
    const { stage, rows } = this;
    const peek = (shown) => {
      clearTimeout(this.lingering);
      this.lingering = null;
      this.body.classList.toggle("controls-peek", shown && this.folded);
    };
    // In use: a panel of the bar is open, or the keyboard is in the rows.
    const inUse = () => rows.some((row) => row.querySelector('[aria-expanded="true"], :focus-visible'));
    const leave = () => {
      if (this.lingering || !this.body.classList.contains("controls-peek")) return;
      this.lingering = setTimeout(() => { this.lingering = null; if (!inUse()) peek(false); }, LINGER_MS);
    };
    stage.addEventListener("pointermove", (event) => {
      if (!this.folded || this.moving || event.pointerType !== "mouse" || event.buttons) return;
      if (rows.some((row) => row.contains(event.target))) { peek(true); return; }
      const box = stage.getBoundingClientRect();
      const [x, y] = [event.clientX - box.left, event.clientY - box.top];
      if (this.body.classList.contains("controls-peek")) {
        // Between and around the rows they stay.
        const bottom = rows[1].offsetTop + rows[1].offsetHeight;
        if (y > bottom + MARGIN_PX) leave(); else peek(true);
        return;
      }
      // They are called from where the bar stands, not from the whole top of the map.
      const half = rows[0].offsetWidth / 2;
      if (y <= rows[0].offsetTop + rows[0].offsetHeight && Math.abs(x - box.width / 2) <= half) peek(true);
    });
    stage.addEventListener("pointerleave", leave);
    edge.addEventListener("click", () => peek(true));
    rows.forEach((row) => {
      row.addEventListener("focusin", () => peek(true));
      row.addEventListener("focusout", leave);
    });
    this.canvas.addEventListener("pointerdown", () => peek(false));
  }

  // ── Folding ───────────────────────────────────────────────────────────────
  _duration() {
    return stillness.matches ? 0 : DURATION_MS;
  }

  _boxes() {
    return new Map([this.canvas, ...document.querySelectorAll(OVERLAYS)].map((node) => [node, node.getBoundingClientRect()]));
  }

  /** The map's box went from `before` to `after`: keep every place where it was on the screen. */
  _holdCamera(before, after) {
    const map = this.map();
    if (!map) return;
    const ours = { refit: true };
    map.resize(ours);
    map.panBy([
      (after.width - before.width) / 2 + after.left - before.left,
      (after.height - before.height) / 2 + after.top - before.top,
    ], { duration: 0 }, ours);
    map.redraw();               // now, not in the next frame: an empty map would flash
  }

  /** The boxes of the unfolded or the folded page, measured without showing it. */
  _measure(folded) {
    const { classList } = this.body;
    const now = classList.contains("map-full");
    classList.add("fold-measure");       // no transitions, the two rows in their place
    classList.toggle("map-full", folded);
    const boxes = this._boxes();
    const shift = this.rows.map((row) => row.getBoundingClientRect().left);
    classList.toggle("map-full", now);
    void this.panel.offsetWidth;
    classList.remove("fold-measure");
    return { boxes, shift };
  }

  /** Move the overlays between two sets of boxes; `[from, to]` are 0 for the first and 1 for the second. */
  _glide(first, second, [from, to], fill) {
    const at = (node, share) => {
      const a = first.get(node), b = second.get(node);
      return { translate: `${(b.left - a.left) * share}px ${(b.top - a.top) * share}px` };
    };
    return [...first.keys()].filter((node) => node !== this.canvas && first.get(node).width && second.get(node)?.width)
      .map((node) => node.animate([at(node, from), at(node, to)], { duration: this._duration(), easing: EASING, fill }));
  }

  /** Give the map the whole width. */
  async fold() {
    if (this.folded || this.moving || !wide.matches) return;
    this.moving = true;
    this.folded = true;
    const home = this.isHome();
    const { boxes: before, shift: beforeRows } = this._measure(false);
    const { boxes: after, shift: afterRows } = this._measure(true);
    document.documentElement.style.setProperty("--fold-width", `${this.panel.offsetWidth}px`);
    this.panel.inert = true;    // out of sight, so out of the Tab key's way
    this.body.classList.add("map-full");
    this._label();
    this._holdCamera(before.get(this.canvas), after.get(this.canvas));
    this._glide(after, before, [1, 0], "none");
    this.rows.forEach((row, index) => row.animate(
      [{ translate: `${beforeRows[index] - afterRows[index]}px 0`, opacity: 1 }, AWAY],
      { duration: this._duration(), easing: EASING }));
    if (home) this.fitHome({ duration: this._duration() });
    await wait(this._duration() + SETTLE_MS);
    if (home) this.fitHome({ duration: 0 });
    this.moving = false;
  }

  /** Bring the panel and the two rows back. Resolves when they are in place. */
  async open() {
    if (!this.folded || this.moving) return;
    this.moving = true;
    const home = this.isHome();
    const { classList } = this.body;
    const { boxes: before, shift: beforeRows } = this._measure(true);
    const { boxes: after, shift: afterRows } = this._measure(false);

    classList.add("map-unfolding");
    const glides = this._glide(before, after, [0, 1], "forwards");
    this.rows.forEach((row, index) => glides.push(row.animate(      // from wherever it is now
      [{ translate: `${afterRows[index] - beforeRows[index]}px 0`, opacity: 1 }],
      { duration: this._duration(), easing: EASING, fill: "forwards" })));
    const [from, to] = [before.get(this.canvas), after.get(this.canvas)];
    if (home) this.fitHome({ duration: this._duration(), left: to.left - from.left, controls: true });
    await wait(this._duration());
    this._finish();
    glides.forEach((glide) => glide.cancel());
    this._holdCamera(from, to);
    if (home) this.fitHome({ duration: 0 });
    await wait(SETTLE_MS);
    this.moving = false;
  }

  _finish() {
    clearTimeout(this.lingering);
    this.folded = false;
    this.body.classList.remove("map-full", "map-unfolding", "controls-peek");
    this.panel.inert = false;
    this._label();
  }
}
