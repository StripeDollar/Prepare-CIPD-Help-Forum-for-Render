(() => {
  "use strict";

  const bySelector = (selector, scope = document) => Array.from(scope.querySelectorAll(selector));
  // Title Case rule used across the site: capitalise the first and last word
  // and every major word (nouns, verbs, adjectives, adverbs, pronouns and any
  // word of four or more letters). Articles, coordinating conjunctions and
  // prepositions of three letters or fewer stay lowercase in the middle of a
  // label ("Rate per Page", "Mark as Read"). "Up", "Out", "Off" and "In" are
  // kept capitalised where they finish a phrasal verb ("Sign Up", "Log In").
  const titleCaseSmallWords = new Set([
    "a", "an", "and", "as", "at", "but", "by", "for", "in", "nor", "of", "on", "or", "per",
    "so", "the", "to", "via", "vs", "yet",
  ]);
  const phrasalVerbs = new Set([
    "log", "logged", "sign", "signed", "check", "checked", "follow", "top", "set", "back", "opt", "opted",
    "plug", "drop", "dropped", "fill", "filled", "hand", "handed", "pick", "picked", "turn", "turned",
  ]);
  const titleCaseSpecialWords = new Map([
    ["ai", "AI"], ["api", "API"], ["apis", "APIs"], ["cips", "CIPS"], ["cipd", "CIPD"],
    ["cmi", "CMI"], ["csv", "CSV"], ["cv", "CV"], ["doc", "DOC"], ["docx", "DOCX"],
    ["eu", "EU"], ["eur", "EUR"], ["faq", "FAQ"], ["faqs", "FAQs"], ["gbp", "GBP"],
    ["gdpr", "GDPR"], ["hr", "HR"], ["id", "ID"], ["ids", "IDs"], ["kes", "KES"],
    ["linkedin", "LinkedIn"], ["otp", "OTP"], ["pdf", "PDF"], ["pin", "PIN"],
    ["seo", "SEO"], ["sms", "SMS"], ["uk", "UK"], ["url", "URL"], ["urls", "URLs"],
    ["us", "US"], ["usa", "USA"], ["usd", "USD"], ["vat", "VAT"], ["whatsapp", "WhatsApp"],
    ["xlsx", "XLSX"], ["youtube", "YouTube"],
  ]);
  const titleCaseWordPattern = /[\p{L}\p{N}]+(?:['\u2019][\p{L}\p{N}]+)*/gu;

  // Email addresses, web addresses and domains must keep their original casing.
  const preservedTokenPattern = /[^\s@<>()]+@[^\s@<>()]+\.[A-Za-z]{2,}|(?:https?:\/\/|www\.)[^\s<>()]+|\b[a-z0-9-]+\.(?:com|co\.uk|org|net|uk|io)\b/gi;

  const toTitleCase = (value) => {
    preservedTokenPattern.lastIndex = 0;
    if (preservedTokenPattern.test(value)) {
      preservedTokenPattern.lastIndex = 0;
      let result = "";
      let cursor = 0;
      for (const match of value.matchAll(preservedTokenPattern)) {
        result += casePlainText(value.slice(cursor, match.index)) + match[0];
        cursor = match.index + match[0].length;
      }
      return result + casePlainText(value.slice(cursor));
    }
    return casePlainText(value);
  };

  const casePlainText = (value) => {
    const words = Array.from(value.matchAll(titleCaseWordPattern));
    if (!words.length) return value;
    const firstWord = words[0].index;
    const lastWord = words[words.length - 1].index;
    let previousWord = "";
    return value.replace(titleCaseWordPattern, (word, offset) => {
      const lower = word.toLocaleLowerCase("en");
      const before = previousWord;
      previousWord = lower;
      // The word after a colon starts a new phrase ("Status: In Review").
      const afterColon = /:[\s\uE000]*$/.test(value.slice(0, offset));
      // "us" is only the country when it was written in capitals ("Contact us" stays a pronoun).
      const special = lower === "us" && word !== "US" ? null : titleCaseSpecialWords.get(lower);
      if (special) return special;
      if (lower === "i") return "I";
      // Acronyms and reference codes keep their casing ("INV-000007", "5CO01", "PDF").
      if (/\p{N}/u.test(word) || (/\p{L}.*\p{L}/u.test(word) && word === word.toLocaleUpperCase("en") && word !== lower)) return word;
      const isParticle = (lower === "in" || lower === "on") && phrasalVerbs.has(before);
      if (titleCaseSmallWords.has(lower) && offset !== firstWord && offset !== lastWord && !afterColon && !isParticle) return lower;
      return lower.charAt(0).toLocaleUpperCase("en") + lower.slice(1);
    });
  };
  window.titleCaseText = toTitleCase;

  const titleCaseTargets = [
    "h1", "h2", "h3", "h4", "h5", "h6", "label", "legend", "th", "dt", "caption", "option", "summary",
    "[class*=\"__label\"]", "[class*=\"-label\"]", "[class*=\"__eyebrow\"]",
    "[class*=\"card\"] [class*=\"label\"]",
    "[class*=\"__level-number\"]", "[class*=\"__level-route\"]", "[class*=\"__level-code\"]",
    ".eyebrow", ".dashboard-kicker", ".blog-tag", ".course-carousel__code",
    ".cmi-course-home__route-menu p", ".cips-course-home__route-title",
    ".admin-module-card strong", ".guide-directory__action", "[data-title-case]",
    ".guide-directory__provider", ".status-badge", ".order-timeline__title", ".writer-funds__item > span",
    ".writer-funds__item > small", ".writer-performance-grid span", ".complaint-response strong",
    "[data-file-label]", ".dashboard-brand__role", ".dashboard-account__meta",
    "nav a:not(.button):not(.btn):not(.dropdown-panel a)",
    ".nav-actions .nav-login", ".utility-links a", ".footer-column a", ".footer-bottom a",
    ".breadcrumbs > a", ".breadcrumbs > span", ".announcement-banner__whatsapp",
    "button", ".button", ".btn",
    // Card names, stat labels, status pills and call-to-action labels.
    ".wd-stat__body > span", ".wd-flag", ".attention-tile__state", ".writer-overview__status",
    ".client-overview__status", ".turnitin-panel__status", ".turnitin-panel__title",
    ".turnitin-panel__list strong", ".turnitin-steps strong", ".moment-card__tag",
    ".provider-card__title", ".provider-card__cta", ".hero-turnitin-card > strong",
    ".hero-turnitin-card__cta", ".stat-card__link", ".activity-list__link", ".text-link",
    ".login-link", ".home-assignment-alert__cta", ".price-summary__row > span",
    ".price-summary__total > span", ".pricing-row > span", ".trust-item > span",
    ".value-item > span", ".hero-stat > span", ".whatsapp-float > span", ".qual-ticker__track li",
    ".announcement-banner__body strong", ".map-placeholder > strong", ".client-action strong",
    ".contact-detail > span > strong", ".client-finance-summary > div > span",
    ".cd-steps__step > span:not([class])", ".cd-todo__text strong", ".cd-help strong",
    ".filter-list a > span:not([class])", "[class*=\"course-home__level\"] > a",
  ].join(",");
  const inputButtonSelector = "input[type=\"button\"], input[type=\"submit\"], input[type=\"reset\"]";
  const titleCaseInputSelector = "input[data-title-case-value], textarea[data-title-case-value]";

  const titleCaseLabelText = (element) => {
    const complexCheckboxLabel = element.matches("label.checkbox-row") && element.querySelector("strong");
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        const parent = node.parentElement;
        if (!parent || parent.closest("svg, script, style, template")) return NodeFilter.FILTER_REJECT;
        // Skip hidden decorations inside a label, but still case visible
        // duplicate copies (such as a looping ticker) that are aria-hidden as a whole.
        const hidden = parent.closest("[aria-hidden=\"true\"]");
        if (hidden && hidden !== element && element.contains(hidden)) return NodeFilter.FILTER_REJECT;
        if (parent.closest(".field-help, .field__help, .helptext")) return NodeFilter.FILTER_REJECT;
        // Proper names such as "ICS Learn" or "PwC Academy" keep their own casing.
        if (parent.closest("[data-keep-case]")) return NodeFilter.FILTER_REJECT;
        if (complexCheckboxLabel && parent !== element && !parent.closest("strong")) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    // Join text nodes with a private-use separator so words in adjacent
    // elements (for example "<span>CIPD</span><small>People</small>") are
    // never merged into a single word before casing.
    const separator = "\uE000";
    const original = nodes.map((node) => node.nodeValue).join(separator);
    const cased = toTitleCase(original);
    if (original === cased) return;
    const parts = cased.split(separator);
    if (parts.length !== nodes.length) return;
    nodes.forEach((node, index) => {
      if (parts[index] !== node.nodeValue) node.nodeValue = parts[index];
    });
  };

  const formatTitleCaseElement = (scope) => {
    const targets = [];
    if (scope.matches?.(titleCaseTargets)) targets.push(scope);
    targets.push(...bySelector(titleCaseTargets, scope));
    targets.forEach(titleCaseLabelText);

    const inputs = [];
    if (scope.matches?.(inputButtonSelector)) inputs.push(scope);
    inputs.push(...bySelector(inputButtonSelector, scope));
    inputs.forEach((input) => { input.value = toTitleCase(input.value); });

    const titleCaseInputs = [];
    if (scope.matches?.(titleCaseInputSelector)) titleCaseInputs.push(scope);
    titleCaseInputs.push(...bySelector(titleCaseInputSelector, scope));
    titleCaseInputs.forEach((input) => { input.value = toTitleCase(input.value); });

    const labelledElements = [];
    if (scope.matches?.("[aria-label], [title], [data-label], optgroup[label]")) labelledElements.push(scope);
    labelledElements.push(...bySelector("[aria-label], [title], [data-label], optgroup[label]", scope));
    labelledElements.forEach((element) => {
      if (element.closest("[data-keep-case]")) return;
      ["aria-label", "title", "data-label", ...(element.matches("optgroup") ? ["label"] : [])].forEach((attribute) => {
        const value = element.getAttribute(attribute);
        if (value) {
          const cased = toTitleCase(value);
          if (value !== cased) element.setAttribute(attribute, cased);
        }
      });
    });
  };

  formatTitleCaseElement(document.body);
  document.addEventListener("change", (event) => {
    if (event.target.matches?.(titleCaseInputSelector)) {
      event.target.value = toTitleCase(event.target.value);
    }
  });
  document.addEventListener("submit", (event) => {
    event.target.querySelectorAll(titleCaseInputSelector).forEach((input) => {
      input.value = toTitleCase(input.value);
    });
  });
  const closestTitleCaseTarget = (element) => {
    for (let current = element; current && current !== document.body; current = current.parentElement) {
      if (current.matches?.(titleCaseTargets)) return current;
    }
    return null;
  };
  const titleCaseObserver = new MutationObserver((records) => {
    const scopes = new Set();
    records.forEach((record) => {
      if (record.type === "attributes") {
        scopes.add(record.target);
      } else if (record.type === "characterData") {
        const target = closestTitleCaseTarget(record.target.parentElement);
        if (target) scopes.add(target);
      } else {
        record.addedNodes.forEach((node) => {
          if (node.nodeType === Node.ELEMENT_NODE) scopes.add(node);
          else if (node.nodeType === Node.TEXT_NODE) {
            const target = closestTitleCaseTarget(node.parentElement);
            if (target) scopes.add(target);
          }
        });
      }
    });
    scopes.forEach(formatTitleCaseElement);
  });
  titleCaseObserver.observe(document.body, {
    attributes: true,
    attributeFilter: ["aria-label", "title", "data-label", "label", "data-title-case-value"],
    childList: true,
    characterData: true,
    subtree: true,
  });
})();
