/**
 * news.js — the News page: what two organisations post on Bluesky, like a blog.
 *
 * For each card of news.html the page asks Bluesky's public service for the
 * latest posts of the card's account and writes them out itself: when, the
 * text with its links, the pictures, the page a post points to, and a link to
 * the post. No sign-in and no key are needed, the backend is not involved,
 * and the page keeps no post.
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
  /** Posts shown for an account. More are asked for, because what an account reposts from others is left out. */
  const POSTS_SHOWN = 6;
  const POSTS_ASKED = 30;
  /** Pictures shown for one post; a post with more says how many are left. */
  const PICTURES_SHOWN = 4;
  /** How long Bluesky may take to answer before the card says the posts did not load. */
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
    return href ? { href, title: String(embed.external.title || ""), site: new URL(href).hostname.replace(/^www\./, "") } : null;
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

  /**
   * One post as an <article>.
   *
   * @param {Object} post - The post as Bluesky sends it (`uri`, `record`, `embed`).
   * @param {string} account - The handle of the account whose card this is.
   * @param {string} language - The language the account writes in, for the text's `lang`.
   * @returns {?HTMLElement} Null for a post with nothing this page shows (no text, picture or page).
   */
  function postElement(post, account, language) {
    const record = post.record || {};
    const article = document.createElement("article");
    article.className = "news-post";

    const posted = new Date(record.createdAt);
    const when = isNaN(posted) ? "" : whenFormat.format(posted);
    if (when) {
      const line = document.createElement("p");
      line.className = "news-post-when";
      const time = document.createElement("time");
      time.dateTime = posted.toISOString();
      time.textContent = when;
      line.append(time);
      article.append(line);
    }

    const text = String(record.text || "");
    if (text.trim()) {
      const body = document.createElement("p");
      body.className = "news-post-text";
      if (language) body.lang = language;
      stretches(text, record.facets).forEach((part) => {
        body.append(part.href ? outsideLink(part.text, part.href) : part.text);
      });
      article.append(body);
    }

    const all = pictures(post.embed);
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

    const page = pointsTo(post.embed);
    if (page) {
      const card = outsideLink("", page.href, "news-post-link");
      const title = document.createElement("span");
      title.className = "news-post-link-title";
      title.textContent = page.title || page.site;
      const site = document.createElement("span");
      site.className = "news-post-link-site";
      site.textContent = page.site;
      card.append(title, site);
      article.append(card);
    }

    if (!article.querySelector(".news-post-text, .news-post-media, .news-post-link")) return null;

    const address = postAddress(account, post.uri);
    if (address) {
      const open = document.createElement("p");
      open.className = "news-post-open";
      const link = outsideLink(I18n.t("Open the post on Bluesky"), address, "text-link");
      // Every post has this link; the date tells them apart for someone who hears the links read out.
      if (when) link.setAttribute("aria-label", I18n.t("Open the post on Bluesky, {when}", { when }));
      open.append(link);
      article.append(open);
    }
    return article;
  }

  // ── Asking Bluesky ──────────────────────────────────────────────────────────

  /** The posts an account wrote itself (no replies, nothing it reposted from others), newest first. */
  async function latestPosts(account) {
    const stop = new AbortController();
    const timer = setTimeout(() => stop.abort(), TIMEOUT_MS);
    try {
      const query = new URLSearchParams({ actor: account, limit: String(POSTS_ASKED), filter: "posts_no_replies" });
      const response = await fetch(`${FEED_URL}?${query}`, {
        signal: stop.signal, credentials: "omit", referrerPolicy: "no-referrer", headers: { Accept: "application/json" },
      });
      if (!response.ok) throw new Error(`Bluesky answered ${response.status}`);
      const answer = await response.json();
      return (Array.isArray(answer.feed) ? answer.feed : [])
        .filter((item) => item && typeof item === "object" && item.post && !item.reason)
        .map((item) => item.post);
    } finally {
      clearTimeout(timer);
    }
  }

  /** Fill one card: its posts, or a sentence that says why there are none, with a way to try again. */
  async function fill(source) {
    const account = source.dataset.account;
    const status = source.querySelector(".news-status");
    const list = source.querySelector(".news-posts");
    const say = (text, retry) => {
      status.replaceChildren(text);
      status.classList.toggle("hidden", !text);
      if (retry) {
        const again = document.createElement("button");
        again.type = "button";
        again.className = "btn-secondary btn-small";
        again.textContent = I18n.t("Try again");
        again.addEventListener("click", () => fill(source));
        status.append(" ", again);
      }
    };

    say(I18n.t("Loading the posts…"));
    list.replaceChildren();
    list.setAttribute("aria-busy", "true");
    try {
      const posts = (await latestPosts(account))
        .map((post) => postElement(post, account, source.dataset.language))
        .filter(Boolean)
        .slice(0, POSTS_SHOWN);
      list.replaceChildren(...posts);
      say(posts.length ? "" : I18n.t("This account has no posts of its own to show."));
    } catch (err) {
      say(I18n.t("The posts could not be loaded from Bluesky. The link above opens the account there."), true);
    } finally {
      list.removeAttribute("aria-busy");
    }
  }

  document.querySelectorAll(".news-source").forEach(fill);
})();
