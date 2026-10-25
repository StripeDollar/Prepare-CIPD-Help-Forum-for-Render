(() => {
  "use strict";

  const bySelector = (selector, scope = document) => Array.from(scope.querySelectorAll(selector));
  const titleCaseSmallWords = new Set([
    "a", "about", "above", "across", "after", "against", "along", "among", "an", "and",
    "around", "as", "at", "before", "behind", "below", "beneath", "beside", "between",
    "beyond", "but", "by", "despite", "down", "during", "except", "for", "from", "if",
    "in", "inside", "into", "near", "nor", "of", "off", "on", "onto", "or", "out", "outside", "over",
    "per", "since", "so", "than", "the", "through", "throughout", "till", "to", "toward",
    "towards", "under", "underneath", "until", "unto", "up", "upon", "via", "versus", "with",
    "within", "without", "yet",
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

  const toTitleCase = (value) => {
    const words = Array.from(value.matchAll(titleCaseWordPattern));
    if (!words.length) return value;
    const firstWord = words[0].index;
    const lastWord = words[words.length - 1].index;
    return value.replace(titleCaseWordPattern, (word, offset) => {
      const lower = word.toLocaleLowerCase("en");
      const special = titleCaseSpecialWords.get(lower);
      if (special) return special;
      if (lower === "i") return "I";
      if (titleCaseSmallWords.has(lower) && offset !== firstWord && offset !== lastWord) return lower;
      return lower.charAt(0).toLocaleUpperCase("en") + lower.slice(1);
    });
  };

  const titleCaseTargets = [
    "h1", "h2", "h3", "h4", "h5", "h6", "label", "legend", "th", "dt", "caption", "option",
    "[class*=\"__label\"]", "[class*=\"-label\"]", "[class*=\"__eyebrow\"]",
    ".eyebrow", ".dashboard-kicker", ".blog-tag", ".course-carousel__code",
    ".guide-directory__provider", ".status-badge", ".order-timeline__title", ".writer-funds__item > span",
    ".writer-funds__item > small", ".writer-performance-grid span", ".complaint-response strong",
    "[data-file-label]", ".dashboard-brand__role", ".dashboard-account__meta", "nav a:not(.button):not(.btn)",
    ".nav-actions .nav-login", ".utility-links a", ".footer-column a", ".footer-bottom a",
    ".breadcrumbs > a", ".breadcrumbs > span", ".announcement-banner__whatsapp",
    "body.home-page button", "body.home-page .button", "body.home-page .btn",
    "body.home-page .home-assignment-alert__cta", "body.home-page input[type=\"button\"]",
    "body.home-page input[type=\"submit\"]", "body.home-page input[type=\"reset\"]",
    "body.dashboard-page button", "body.dashboard-page .button", "body.dashboard-page .btn",
    "body.dashboard-page input[type=\"button\"]", "body.dashboard-page input[type=\"submit\"]",
    "body.dashboard-page input[type=\"reset\"]",
  ].join(",");
  const inputButtonSelector = [
    "body.home-page input[type=\"button\"]", "body.home-page input[type=\"submit\"]",
    "body.home-page input[type=\"reset\"]", "body.dashboard-page input[type=\"button\"]",
    "body.dashboard-page input[type=\"submit\"]", "body.dashboard-page input[type=\"reset\"]",
  ].join(",");

  const titleCaseLabelText = (element) => {
    const complexCheckboxLabel = element.matches("label.checkbox-row") && element.querySelector("strong");
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        const parent = node.parentElement;
        if (!parent || parent.closest("svg, script, style, template, [aria-hidden=\"true\"]")) return NodeFilter.FILTER_REJECT;
        if (parent.closest(".field-help, .field__help, .helptext")) return NodeFilter.FILTER_REJECT;
        if (complexCheckboxLabel && parent !== element && !parent.closest("strong")) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    const original = nodes.map((node) => node.nodeValue).join("");
    const cased = toTitleCase(original);
    if (original === cased) return;
    let offset = 0;
    nodes.forEach((node) => {
      const nextValue = cased.slice(offset, offset + node.nodeValue.length);
      offset += node.nodeValue.length;
      if (nextValue !== node.nodeValue) node.nodeValue = nextValue;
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

    const labelledElements = [];
    if (scope.matches?.("[aria-label], [title]")) labelledElements.push(scope);
    labelledElements.push(...bySelector("[aria-label], [title]", scope));
    labelledElements.forEach((element) => {
      ["aria-label", "title"].forEach((attribute) => {
        const value = element.getAttribute(attribute);
        if (value) {
          const cased = toTitleCase(value);
          if (value !== cased) element.setAttribute(attribute, cased);
        }
      });
    });
  };

  formatTitleCaseElement(document.body);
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
    attributeFilter: ["aria-label", "title"],
    childList: true,
    characterData: true,
    subtree: true,
  });
})();
