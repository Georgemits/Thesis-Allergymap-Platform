/**
 * news.js — the News page: what two organisations post on Bluesky, as one feed.
 *
 * The page asks Bluesky's public service for the posts of the accounts that
 * news.html names, puts them in one column, newest first whoever wrote them,
 * and writes each one out as a box: who and when, the pictures, the text with
 * its links, the page it points to, and a link to the post. Older posts are
 * asked for as the visitor scrolls down. No sign-in and no key are needed,
 * the backend is not involved, and the page keeps no post.
 *
 * Why Bluesky: the first version of this page (8 December 2026) used X's
 * embedded timeline. X hands the posts of an account to another site only for
 * some visitors who are signed in to X; in the trials it answered "Rate limit
 * exceeded" and the page showed no post. Bluesky gives the posts of a public
 * account to anyone who asks (https://docs.bsky.app/docs/api/app-bsky-feed-get-author-feed).
 *
 * What comes from Bluesky is written by other people, so nothing of it is
 * ever put into the page as markup: every text goes in as text, a link is
 * kept only when it is a web address (http or https), and a picture only when
 * it comes from Bluesky's own servers.
 */
(() => {
  /** Bluesky's public service: the posts of one account, newest first. */
  const FEED_URL = "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed";
  /** An account, a post and a hashtag as pages of Bluesky. */
  const PROFILE_URL = "https://bsky.app/profile/";
  const HASHTAG_URL = "https://bsky.app/hashtag/";
  /** The servers Bluesky keeps pictures and video stills on; a picture from anywhere else is left out. */
  const MEDIA_HOSTS = ["cdn.bsky.app", "video.bsky.app"];
  /** Boxes added to the feed at a time, and posts asked of Bluesky at a time (reposts are left out of them). */
  const BOXES_ADDED = 10;
  const POSTS_ASKED = 30;
  /** Answers in a row that may hold nothing to show before an account counts as finished. */
  const EMPTY_ANSWERS = 5;
  /** How near the end of the feed, in pixels, the visitor comes before older posts are asked for. */
  const AHEAD_PX = 800;
  /** Pictures shown for one post; a post with more says how many are left. */
  const PICTURES_SHOWN = 4;
  /** How long Bluesky may take to answer before the page says the posts did not load. */
  const TIMEOUT_MS = 12000;

  const whenFormat = new Intl.DateTimeFormat(I18n.locale, {
    timeZone: "Europe/Athens", day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();

  // ── What may be kept of an address that came from Bluesky ───────────────────

  /** `value` as a web address, or null when it is anything else (`javascript:`, `data:`, not an address). */
  function webAddress(value) {
    try {
      const url = new URL(String(value));
      return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
    } catch (err) {
      return null;
    }
  }

  /** `value` as the address of a picture on Bluesky's own servers, or null. */
  function mediaAddress(value) {
    try {
      const url = new URL(String(value));
      return url.protocol === "https:" && MEDIA_HOSTS.includes(url.hostname) ? url.href : null;
    } catch (err) {
      return null;
    }
  }

  /** The page of a post on Bluesky, from its `at://…/app.bsky.feed.post/<key>` name; null when the name is not one. */
  function postAddress(account, uri) {
    const key = String(uri || "").split("/").pop();
    return /^[A-Za-z0-9]+$/.test(key) ? `${PROFILE_URL}${account}/post/${key}` : null;
  }

  // ── The text of a post, with its links ──────────────────────────────────────

  /** Where a marked stretch of a post's text leads: a web page, an account, or a hashtag. */
  function facetAddress(facet) {
    const feature = (facet.features || [])[0] || {};
    if (feature.$type === "app.bsky.richtext.facet#link") return webAddress(feature.uri);
    if (feature.$type === "app.bsky.richtext.facet#mention" && /^did:[a-z]+:[A-Za-z0-9._:%-]+$/.test(feature.did || "")) {
      return PROFILE_URL + feature.did;
    }
    if (feature.$type === "app.bsky.richtext.facet#tag" && feature.tag) return HASHTAG_URL + encodeURIComponent(feature.tag);
    return null;
  }

  /**
   * A post's text cut into plain stretches and links.
   *
   * Bluesky marks the links of a text by position, counted in bytes of UTF-8
   * (not in characters), so the text is cut as bytes. A mark that is out of
   * range, leads nowhere this page accepts, or overlaps an earlier one is
   * dropped, and its stretch stays plain text.
   *
   * @param {string} text - The post's text.
   * @param {Array} facets - Its marks: `{ index: { byteStart, byteEnd }, features: [...] }`.
   * @returns {Array<{text: string, href?: string}>} The stretches, in order.
   */
  function stretches(text, facets) {
    const bytes = encoder.encode(text);
    const marks = (Array.isArray(facets) ? facets : [])
      .map((facet) => ({ start: (facet.index || {}).byteStart, end: (facet.index || {}).byteEnd, href: facetAddress(facet) }))
      .filter((mark) => Number.isInteger(mark.start) && Number.isInteger(mark.end)
        && mark.start >= 0 && mark.end > mark.start && mark.end <= bytes.length && mark.href)
      .sort((a, b) => a.start - b.start);
    const parts = [];
    let at = 0;
    marks.forEach((mark) => {
      if (mark.start < at) return;
      if (mark.start > at) parts.push({ text: decoder.decode(bytes.slice(at, mark.start)) });
      parts.push({ text: decoder.decode(bytes.slice(mark.start, mark.end)), href: mark.href });
      at = mark.end;
    });
    if (at < bytes.length) parts.push({ text: decoder.decode(bytes.slice(at)) });
    return parts;
  }

  // ── What a post carries besides its text ────────────────────────────────────

  /** The pictures of a post (a video counts as its still picture), whatever form Bluesky sent them in. */
  function pictures(embed) {
    if (!embed) return [];
    const one = (src, item, video) => ({ src: mediaAddress(src), alt: String(item.alt || ""), ratio: item.aspectRatio, video });
    let found = [];
    if (embed.$type === "app.bsky.embed.images#view") found = (embed.images || []).map((image) => one(image.thumb, image, false));
    if (embed.$type === "app.bsky.embed.gallery#view") found = (embed.items || []).map((item) => one(item.thumbnail, item, false));
    if (embed.$type === "app.bsky.embed.video#view") found = [one(embed.thumbnail, embed, true)];
    if (embed.$type === "app.bsky.embed.recordWithMedia#view") found = pictures(embed.media);
    return found.filter((picture) => picture.src);
  }

  /** The web page a post points to with a card of its own, or null. */
  function pointsTo(embed) {
    if (!embed) return null;
    if (embed.$type === "app.bsky.embed.recordWithMedia#view") return pointsTo(embed.media);
    if (embed.$type !== "app.bsky.embed.external#view" || !embed.external) return null;
    const href = webAddress(embed.external.uri);
    return href ? { href, title: String(embed.external.title || ""), site: new URL(href).hostname.replace(/^www\./, ""),
      picture: mediaAddress(embed.external.thumb) } : null;
  }

  // ── Writing a post into the page ────────────────────────────────────────────

  /** A link that opens beside the page and tells the other site nothing about this one. */
  function outsideLink(text, href, className) {
    const link = document.createElement("a");
    link.href = href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = text;
    if (className) link.className = className;
    return link;
  }

  function pictureElement(picture) {
    const image = document.createElement("img");
    image.src = picture.src;
    image.alt = picture.alt;
    image.loading = "lazy";
    image.decoding = "async";
    image.referrerPolicy = "no-referrer";
    const ratio = picture.ratio || {};
    if (Number.isFinite(ratio.width) && Number.isFinite(ratio.height) && ratio.width > 0 && ratio.height > 0) {
      image.width = ratio.width;        // the shape is known before the picture arrives, so the page does not jump
      image.height = ratio.height;
    }
    return image;
  }

  /** Who wrote a post and when, over it: the account's picture (or its first letter), its name, the time. */
  function headElement(post, source, posted) {
    const head = document.createElement("header");
    head.className = "news-post-head";
    const face = document.createElement("span");
    face.className = "news-post-face";
    face.setAttribute("aria-hidden", "true");
    const portrait = mediaAddress((post.author || {}).avatar);
    face.append(portrait ? pictureElement({ src: portrait, alt: "" }) : source.name.charAt(0));
    const who = document.createElement("div");
    const name = document.createElement("h2");
    name.className = "news-post-name";
    name.textContent = source.name;
    who.append(name);
    if (!isNaN(posted)) {
      const time = document.createElement("time");
      time.className = "news-post-when";
      time.dateTime = posted.toISOString();
      time.textContent = whenFormat.format(posted);
      who.append(time);
    }
    head.append(face, who);
    return head;
  }

  /** The text of a post, cut after a few lines (css/style.css), and the button that shows the rest of it. */
  function textElements(text, facets, language) {
    const body = document.createElement("p");
    body.className = "news-post-text is-cut";
    if (language) body.lang = language;
    stretches(text, facets).forEach((part) => {
      body.append(part.href ? outsideLink(part.text, part.href) : part.text);
    });
    const more = document.createElement("button");
    more.type = "button";
    more.className = "link-button news-post-more hidden";
    more.textContent = I18n.t("Show the whole text");
    const open = () => {
      body.classList.remove("is-cut");
      more.remove();
    };
    more.addEventListener("click", open);
    body.addEventListener("focusin", open);      // the keyboard reached a link that may be in the hidden lines
    return [body, more];
  }

  /** Offer "Show the whole text" on the posts whose text does not fit in its lines, and only on those. */
  function markCutTexts() {
    feed.querySelectorAll(".news-post-text.is-cut").forEach((body) => {
      body.nextElementSibling.classList.toggle("hidden", body.scrollHeight <= body.clientHeight + 1);
    });
  }

  /**
   * One post as an <article>, the box of the feed.
   *
   * @param {Object} post - The post as Bluesky sends it (`uri`, `author`, `record`, `embed`).
   * @param {Object} source - The account it is from: `account`, `name`, `language`.
   * @returns {?HTMLElement} Null for a post with nothing this page shows (no text, picture or page).
   */
  function postElement(post, source) {
    const record = post.record || {};
    const text = String(record.text || "");
    const all = pictures(post.embed);
    const page = pointsTo(post.embed);
    if (!text.trim() && !all.length && !page) return null;

    const article = document.createElement("article");
    article.className = "card news-post";
    const posted = new Date(record.createdAt);
    article.append(headElement(post, source, posted));

    if (all.length) {
      const shown = all.slice(0, PICTURES_SHOWN);
      const media = document.createElement("div");
      media.className = `news-post-media news-post-media-${shown.length}`;
      shown.forEach((picture) => media.append(pictureElement(picture)));
      article.append(media);
      const notes = [];
      if (all.some((picture) => picture.video)) notes.push(I18n.t("Video: it plays in the post on Bluesky."));
      if (all.length > shown.length) {
        const more = all.length - shown.length;
        notes.push(I18n.tn("{n} more picture in the post.", "{n} more pictures in the post.", more));
      }
      if (notes.length) {
        const note = document.createElement("p");
        note.className = "news-post-note";
        note.textContent = notes.join(" ");
        article.append(note);
      }
    }

    if (text.trim()) article.append(...textElements(text, record.facets, source.language));

    if (page) {
      const card = outsideLink("", page.href, "news-post-link");
      const title = document.createElement("span");
      title.className = "news-post-link-title";
      title.textContent = page.title || page.site;
      const site = document.createElement("span");
      site.className = "news-post-link-site";
      site.textContent = page.site;
      if (page.picture) card.append(pictureElement({ src: page.picture, alt: "" }));
      card.append(title, site);
      article.append(card);
    }

    const address = postAddress(source.account, post.uri);
    if (address) {
      const open = document.createElement("p");
      open.className = "news-post-open";
      const link = outsideLink(I18n.t("Open the post on Bluesky"), address, "text-link");
      // Every post has this link; the date tells them apart for someone who hears the links read out.
      if (!isNaN(posted)) {
        link.setAttribute("aria-label", I18n.t("Open the post on Bluesky, {when}", { when: whenFormat.format(posted) }));
      }
      open.append(link);
      article.append(open);
    }
    return article;
  }

  // ── Asking Bluesky, one account at a time ───────────────────────────────────

  /**
   * The next posts of one account, older than those it already gave.
   *
   * They wait in `source.waiting`; `source.cursor` is Bluesky's mark of where
   * to go on from, and `source.finished` says there is nothing older.
   */
  async function askFor(source) {
    const stop = new AbortController();
    const timer = setTimeout(() => stop.abort(), TIMEOUT_MS);
    try {
      const query = new URLSearchParams({ actor: source.account, limit: String(POSTS_ASKED), filter: "posts_no_replies" });
      if (source.cursor) query.set("cursor", source.cursor);
      const response = await fetch(`${FEED_URL}?${query}`, {
        signal: stop.signal, credentials: "omit", referrerPolicy: "no-referrer", headers: { Accept: "application/json" },
      });
      if (!response.ok) throw new Error(`Bluesky answered ${response.status}`);
      const answer = await response.json();
      const items = Array.isArray(answer.feed) ? answer.feed : [];
      items.filter((item) => item && typeof item === "object" && item.post && !item.reason).forEach(({ post }) => {
        const box = postElement(post, source);
        if (!box) return;
        const written = Date.parse((post.record || {}).createdAt);
        source.waiting.push({ box, written: isNaN(written) ? 0 : written });
      });
      source.finished = !items.length || !answer.cursor || answer.cursor === source.cursor;
      source.cursor = answer.cursor;
    } finally {
      clearTimeout(timer);
    }
  }

  /** Make sure a post of the account is waiting, unless it has no more. Throws when Bluesky does not answer. */
  async function fill(source) {
    for (let asked = 0; !source.waiting.length && !source.finished; asked += 1) {
      if (asked === EMPTY_ANSWERS) source.finished = true;
      else await askFor(source);
    }
  }

  // ── The feed: the accounts put together, newest first ───────────────────────

  const feed = document.getElementById("newsFeed");
  const status = document.getElementById("newsStatus");
  const older = document.getElementById("newsOlder");
  const sources = [...document.querySelectorAll(".news-source")].map((element) => ({
    account: element.dataset.account, language: element.dataset.language,
    name: element.querySelector(".news-source-name").textContent.trim(),
    waiting: [], cursor: null, finished: false,
  }));
  let busy = false;

  /**
   * Add the next boxes to the feed.
   *
   * The next box is the newest of the posts waiting, so every account must
   * have one waiting (or be finished) before it is chosen. An account that
   * does not answer at the start is left out, and the page says whose posts
   * are missing; "Try again" then starts the feed over, so that they come in
   * at their own place. One that stops answering later stops the feed where
   * it is, and "Try again" goes on from there.
   */
  async function addPosts() {
    if (busy) return;
    busy = true;
    nearEnd.unobserve(older);
    older.classList.add("hidden");
    feed.setAttribute("aria-busy", "true");
    say(I18n.t("Loading the posts…"));
    const starting = !feed.childElementCount;
    let stopped = false;
    for (let added = 0; added < BOXES_ADDED; added += 1) {
      await Promise.all(sources.map((source) => fill(source).catch(() => {
        if (starting) Object.assign(source, { finished: true, failed: true });
        else stopped = true;
      })));
      if (stopped) break;
      const next = sources.filter((source) => source.waiting.length)
        .sort((a, b) => b.waiting[0].written - a.waiting[0].written)[0];
      if (!next) break;
      feed.append(next.waiting.shift().box);
    }
    markCutTexts();
    feed.removeAttribute("aria-busy");
    busy = false;

    if (stopped) {
      say(I18n.t("Older posts could not be loaded from Bluesky."), addPosts);
      return;
    }
    const more = sources.some((source) => source.waiting.length || !source.finished);
    const missing = sources.filter((source) => source.failed).map((source) => source.name);
    if (missing.length === sources.length && !more) {
      say(I18n.t("The posts could not be loaded from Bluesky. The links to the accounts open them there."), startOver);
    } else if (missing.length) {
      say(I18n.t("Posts of {name} could not be loaded from Bluesky.", { name: missing.join(", ") }), startOver);
    } else if (more) {
      say("");
    } else {
      say(feed.childElementCount ? I18n.t("There are no older posts.") : I18n.t("The accounts have no posts of their own to show."));
    }
    if (more) {
      older.classList.remove("hidden");
      nearEnd.observe(older);        // looks again at once: the end may still be in sight
    }
  }

  /** The line under the feed: what is happening, and "Try again" when something failed (`retry` is what it does). */
  function say(text, retry) {
    status.replaceChildren(text);
    status.classList.toggle("hidden", !text);
    if (!retry) return;
    const again = document.createElement("button");
    again.type = "button";
    again.className = "btn-secondary btn-small";
    again.textContent = I18n.t("Try again");
    again.addEventListener("click", retry);
    status.append(" ", again);
  }

  function startOver() {
    if (busy) return;
    sources.forEach((source) => Object.assign(source, { waiting: [], cursor: null, finished: false, failed: false }));
    feed.replaceChildren();
    addPosts();
  }

  const nearEnd = new IntersectionObserver((entries) => {
    if (entries.some((entry) => entry.isIntersecting)) addPosts();
  }, { rootMargin: `${AHEAD_PX}px 0px` });

  // On a narrow screen the accounts stand over the feed: closed, so that the posts come first.
  if (window.matchMedia("(max-width: 820px)").matches) document.getElementById("newsOrigins").open = false;
  older.addEventListener("click", addPosts);
  window.addEventListener("resize", markCutTexts);
  if (document.fonts) document.fonts.ready.then(markCutTexts);      // the page's own letters may need more lines
  addPosts();
})();
