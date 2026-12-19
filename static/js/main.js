(() => {
  "use strict";

  const root = document.documentElement;
  const bySelector = (selector, scope = document) => Array.from(scope.querySelectorAll(selector));

  const renderIcons = () => {
    if (window.lucide && typeof window.lucide.createIcons === "function") {
      window.lucide.createIcons();
    }
  };
  const iconElement = (name) => {
    const icon = document.createElement("i");
    icon.setAttribute("data-lucide", name);
    icon.setAttribute("aria-hidden", "true");
    return icon;
  };

  const updateThemeColor = (theme) => {
    const themeColor = document.querySelector('meta[name="theme-color"]');
    if (themeColor) themeColor.setAttribute("content", theme === "dark" ? "#101a33" : "#172d59");
  };

  const setTheme = (theme) => {
    root.dataset.theme = theme;
    localStorage.setItem("cipd-help-theme", theme);
    updateThemeColor(theme);
    bySelector("[data-theme-toggle]").forEach((button) => {
      const isDark = theme === "dark";
      button.setAttribute("aria-label", isDark ? "Use light mode" : "Use dark mode");
      button.setAttribute("title", isDark ? "Use light mode" : "Use dark mode");
      const icon = button.querySelector("svg");
      if (icon) {
        icon.replaceWith(iconElement(isDark ? "sun" : "moon"));
      }
    });
    renderIcons();
  };

  const savedTheme = localStorage.getItem("cipd-help-theme");
  if (savedTheme === "dark" || savedTheme === "light") {
    root.dataset.theme = savedTheme;
  } else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
    root.dataset.theme = "dark";
  }
  updateThemeColor(root.dataset.theme || "light");

  bySelector("[data-theme-toggle]").forEach((button) => {
    button.addEventListener("click", () => setTheme(root.dataset.theme === "dark" ? "light" : "dark"));
  });

  const header = document.querySelector("[data-header]");
  const updateHeader = () => {
    if (header) header.classList.toggle("is-scrolled", window.scrollY > 8);
  };
  updateHeader();
  window.addEventListener("scroll", updateHeader, { passive: true });

  const menuToggle = document.querySelector("[data-menu-toggle]");
  const primaryNav = document.querySelector("[data-primary-nav]");
  const closeMobileMenu = (restoreFocus = false) => {
    if (!menuToggle || !primaryNav || !primaryNav.classList.contains("open")) return;
    primaryNav.classList.remove("open");
    document.body.classList.remove("menu-open");
    menuToggle.setAttribute("aria-expanded", "false");
    menuToggle.setAttribute("aria-label", "Open menu");
    const currentIcon = menuToggle.querySelector("svg");
    if (currentIcon) {
      currentIcon.replaceWith(iconElement("menu"));
      renderIcons();
    }
    if (restoreFocus) menuToggle.focus();
  };
  if (menuToggle && primaryNav) {
    menuToggle.addEventListener("click", () => {
      const isOpen = primaryNav.classList.toggle("open");
      document.body.classList.toggle("menu-open", isOpen);
      menuToggle.setAttribute("aria-expanded", String(isOpen));
      menuToggle.setAttribute("aria-label", isOpen ? "Close menu" : "Open menu");
      const currentIcon = menuToggle.querySelector("svg");
      if (currentIcon) {
        currentIcon.replaceWith(iconElement(isOpen ? "x" : "menu"));
        renderIcons();
      }
    });
    bySelector("a", primaryNav).forEach((link) => {
      link.addEventListener("click", () => closeMobileMenu());
    });
  }

  // Announce the current page to assistive technology and highlight it visually.
  if (primaryNav) {
    const currentPath = window.location.pathname.replace(/\/+$/, "") || "/";
    bySelector("a[href]", primaryNav).forEach((link) => {
      let linkPath;
      try {
        const url = new URL(link.getAttribute("href"), window.location.origin);
        if (url.origin !== window.location.origin || url.hash) return;
        linkPath = url.pathname.replace(/\/+$/, "") || "/";
      } catch (_error) {
        return;
      }
      if (linkPath !== currentPath) return;
      link.setAttribute("aria-current", "page");
      link.closest(".nav-dropdown")?.querySelector("[data-dropdown-toggle]")?.classList.add("active");
    });
  }

  const closeDropdowns = () => {
    bySelector(".nav-dropdown.open").forEach((dropdown) => {
      dropdown.classList.remove("open");
      const toggle = dropdown.querySelector("[data-dropdown-toggle]");
      if (toggle) toggle.setAttribute("aria-expanded", "false");
    });
  };
  bySelector("[data-dropdown-toggle]").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      const parent = button.closest(".nav-dropdown");
      const open = parent.classList.toggle("open");
      button.setAttribute("aria-expanded", String(open));
      bySelector(".nav-dropdown").filter((dropdown) => dropdown !== parent).forEach((dropdown) => {
        dropdown.classList.remove("open");
        const toggle = dropdown.querySelector("[data-dropdown-toggle]");
        if (toggle) toggle.setAttribute("aria-expanded", "false");
      });
    });
  });
  document.addEventListener("click", (event) => {
    if (!event.target.closest(".nav-dropdown")) closeDropdowns();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    closeDropdowns();
    closeMobileMenu(true);
  });

  // Running image marquee: a visible pause control (WCAG 2.2.2) that also
  // stops the qualification ticker. Reduced-motion users get a still,
  // swipeable row instead, so the control is hidden for them.
  const marqueeReducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  bySelector("[data-marquee]").forEach((marquee) => {
    const toggle = marquee.querySelector("[data-marquee-toggle]");
    if (!toggle) return;
    if (marqueeReducedMotion) {
      toggle.hidden = true;
      return;
    }
    toggle.addEventListener("click", () => {
      const paused = marquee.classList.toggle("is-paused");
      const label = paused ? "Play moving images" : "Pause moving images";
      toggle.setAttribute("aria-pressed", String(paused));
      toggle.setAttribute("aria-label", label);
      toggle.setAttribute("title", label);
      const currentIcon = toggle.querySelector("svg, i");
      if (currentIcon) currentIcon.replaceWith(iconElement(paused ? "play" : "pause"));
      renderIcons();
    });
  });

  // Course providers: one tab per awarding body so CIPD, CMI and CIPS centres
  // are never shown together. Without JavaScript every section stays visible.
  const centreTabList = document.querySelector("[data-centre-tabs]");
  if (centreTabList) {
    const tabs = bySelector("[data-centre-tab]", centreTabList);
    const panels = bySelector("[data-centre-panel]");
    const selectBody = (key, { focusPanel = false, updateHash = false } = {}) => {
      if (!tabs.some((tab) => tab.dataset.centreTab === key)) return false;
      tabs.forEach((tab) => {
        const active = tab.dataset.centreTab === key;
        tab.setAttribute("aria-selected", String(active));
        tab.setAttribute("tabindex", active ? "0" : "-1");
        tab.classList.toggle("is-active", active);
      });
      panels.forEach((panel) => {
        panel.hidden = panel.dataset.centrePanel !== key;
      });
      if (updateHash && window.history && window.history.replaceState) window.history.replaceState(null, "", `#${key}`);
      if (focusPanel) document.getElementById(key)?.focus({ preventScroll: true });
      return true;
    };
    const keyFromHash = () => {
      const hash = window.location.hash.replace("#", "");
      return hash.split("-")[0];
    };
    centreTabList.classList.add("is-enhanced");
    if (!selectBody(keyFromHash())) selectBody(tabs[0].dataset.centreTab);
    const hashTarget = window.location.hash && document.getElementById(window.location.hash.slice(1));
    if (hashTarget && hashTarget.matches(".centres-country")) hashTarget.scrollIntoView();
    tabs.forEach((tab, index) => {
      tab.addEventListener("click", (event) => {
        event.preventDefault();
        selectBody(tab.dataset.centreTab, { updateHash: true });
      });
      tab.addEventListener("keydown", (event) => {
        const moves = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };
        let next = null;
        if (event.key in moves) next = (index + moves[event.key] + tabs.length) % tabs.length;
        if (event.key === "Home") next = 0;
        if (event.key === "End") next = tabs.length - 1;
        if (next === null) return;
        event.preventDefault();
        tabs[next].focus();
        selectBody(tabs[next].dataset.centreTab, { updateHash: true });
      });
    });
    window.addEventListener("hashchange", () => {
      if (selectBody(keyFromHash())) document.getElementById("tab-" + keyFromHash())?.scrollIntoView({ block: "start" });
    });
    bySelector(".centres-hero__stat a").forEach((link) => {
      link.addEventListener("click", (event) => {
        const key = link.getAttribute("href").slice(1);
        if (!selectBody(key, { updateHash: true })) return;
        event.preventDefault();
        centreTabList.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
  }

  // Service map: pointing at a country in the list highlights its pin and
  // shape on the map, and the other way round.
  bySelector("[data-service-map]").forEach((map) => {
    const section = map.closest("section") || document;
    const scroller = map.querySelector(".service-map__scroller");
    if (scroller && scroller.scrollWidth > scroller.clientWidth) {
      scroller.scrollLeft = scroller.scrollWidth - scroller.clientWidth;
    }
    const setActive = (code) => {
      bySelector("[data-country], [data-map-country]", section).forEach((element) => {
        const elementCode = element.dataset.country || element.dataset.mapCountry;
        element.classList.toggle("is-active", Boolean(code) && elementCode === code);
      });
      map.classList.toggle("has-active", Boolean(code));
    };
    bySelector("[data-map-country], .map-pin", section).forEach((element) => {
      const code = element.dataset.mapCountry || element.dataset.country;
      element.addEventListener("pointerenter", () => setActive(code));
      element.addEventListener("pointerleave", () => setActive(null));
      element.addEventListener("focus", () => setActive(code));
      element.addEventListener("blur", () => setActive(null));
    });
  });

  bySelector(".flash-dismiss").forEach((button) => {
    button.addEventListener("click", () => button.closest(".flash-message")?.remove());
  });

  const formErrorMessage = (control) => {
    if (control.validity.valueMissing) {
      return control.type === "checkbox" ? "Please confirm this selection before continuing." : "This field is required.";
    }
    if (control.type === "email" && control.validity.typeMismatch) {
      return "Enter an approved email address, such as a Gmail, Yahoo, Microsoft, Apple, business .com, or educational address.";
    }
    if ((control.type === "tel" || control.name === "phone_number") && control.validity.patternMismatch) {
      return "Use international format with a + country code and no spaces, for example +447700900000.";
    }
    if (control.dataset.passwordConfirm && control.validationMessage === "Passwords do not match.") {
      return "The passwords do not match. Enter the same password in both fields.";
    }
    if (control.validity.tooShort) {
      return "Use at least 12 characters with upper- and lower-case letters, a number and a symbol.";
    }
    return control.validationMessage || "Please correct this field before continuing.";
  };

  const clientErrorHost = (field) => {
    let host = field.querySelector(".field-error-list--client");
    if (!host) {
      host = document.createElement("p");
      host.className = "field-error-list field-error-list--client";
      host.setAttribute("role", "alert");
      host.setAttribute("aria-live", "assertive");
      field.append(host);
    }
    return host;
  };

  const showClientFieldError = (control, message) => {
    const field = control.closest(".field");
    if (!field || !message) return;
    field.classList.add("is-client-invalid");
    control.setAttribute("aria-invalid", "true");
    clientErrorHost(field).textContent = message;
  };

  const clearClientFieldError = (control) => {
    const field = control.closest(".field");
    if (!field) return;
    field.classList.remove("is-client-invalid");
    field.querySelector(".field-error-list--client")?.remove();
    if (control.dataset.serverInvalid !== "true") control.removeAttribute("aria-invalid");
  };

  const syncPasswordConfirmation = (confirmation) => {
    const original = document.getElementById(confirmation.dataset.passwordConfirm || "");
    if (!original) return;
    const mismatched = Boolean(confirmation.value) && confirmation.value !== original.value;
    confirmation.setCustomValidity(mismatched ? "Passwords do not match." : "");
    if (mismatched && confirmation.dataset.clientErrorVisible === "true") {
      showClientFieldError(confirmation, formErrorMessage(confirmation));
    } else if (!mismatched && confirmation.validity.valid) {
      clearClientFieldError(confirmation);
    }
  };

  bySelector("form").forEach((form) => {
    bySelector(".notice", form).forEach((notice) => {
      if (!notice.querySelector(".errorlist")) return;
      notice.classList.add("form-alert", "form-alert--error");
      notice.setAttribute("role", "alert");
    });

    bySelector("input, select, textarea", form).forEach((control) => {
      if (control.getAttribute("aria-invalid") === "true") control.dataset.serverInvalid = "true";

      control.addEventListener("invalid", () => {
        control.dataset.clientErrorVisible = "true";
        showClientFieldError(control, formErrorMessage(control));
      });

      const clearWhenValid = () => {
        if (control.dataset.passwordConfirm) syncPasswordConfirmation(control);
        if (control.validity.valid) {
          control.dataset.clientErrorVisible = "false";
          clearClientFieldError(control);
        }
      };
      control.addEventListener("input", clearWhenValid);
      control.addEventListener("change", clearWhenValid);
    });

    bySelector("[data-password-confirm]", form).forEach((confirmation) => {
      const original = document.getElementById(confirmation.dataset.passwordConfirm || "");
      original?.addEventListener("input", () => syncPasswordConfirmation(confirmation));
    });
  });

  bySelector("[data-accordion]").forEach((accordion) => {
    bySelector(".accordion-trigger", accordion).forEach((button) => {
      button.addEventListener("click", () => {
        const item = button.closest(".accordion-item");
        const isOpen = item.classList.toggle("open");
        button.setAttribute("aria-expanded", String(isOpen));
        if (accordion.dataset.multiple !== "true") {
          bySelector(".accordion-item.open", accordion).filter((entry) => entry !== item).forEach((entry) => {
            entry.classList.remove("open");
            entry.querySelector(".accordion-trigger")?.setAttribute("aria-expanded", "false");
          });
        }
      });
    });
  });

  bySelector("[data-review-carousel]").forEach((carousel) => {
    const slides = bySelector(".review-slide", carousel);
    const position = carousel.querySelector("[data-carousel-position]");
    let index = slides.findIndex((slide) => slide.classList.contains("active"));
    if (index < 0) index = 0;
    const showSlide = (nextIndex) => {
      index = (nextIndex + slides.length) % slides.length;
      slides.forEach((slide, slideIndex) => {
        slide.classList.toggle("active", slideIndex === index);
        slide.setAttribute("aria-hidden", String(slideIndex !== index));
      });
      if (position) position.textContent = `${index + 1} of ${slides.length}`;
    };
    bySelector("[data-carousel-prev]", carousel).forEach((button) => button.addEventListener("click", () => showSlide(index - 1)));
    bySelector("[data-carousel-next]", carousel).forEach((button) => button.addEventListener("click", () => showSlide(index + 1)));
    carousel.addEventListener("keydown", (event) => {
      if (event.key === "ArrowLeft") {
        event.preventDefault();
        showSlide(index - 1);
      }
      if (event.key === "ArrowRight") {
        event.preventDefault();
        showSlide(index + 1);
      }
    });
    showSlide(index);
  });

  const initHomeExperience = () => {
    const home = document.querySelector(".home-page");
    if (!home) return;

    const reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    home.classList.add("is-home-enhanced");

    const bindImageMotion = (element, prefix, distance) => {
      if (!element || reducedMotion || !window.matchMedia || !window.matchMedia("(min-width: 861px)").matches) return;
      element.addEventListener("pointermove", (event) => {
        if (event.pointerType && event.pointerType !== "mouse") return;
        const bounds = element.getBoundingClientRect();
        const x = ((event.clientX - bounds.left) / bounds.width - 0.5) * distance;
        const y = ((event.clientY - bounds.top) / bounds.height - 0.5) * distance;
        element.style.setProperty(`--${prefix}-x`, `${x.toFixed(2)}px`);
        element.style.setProperty(`--${prefix}-y`, `${y.toFixed(2)}px`);
      });
      element.addEventListener("pointerleave", () => {
        element.style.setProperty(`--${prefix}-x`, "0px");
        element.style.setProperty(`--${prefix}-y`, "0px");
      });
    };

    bindImageMotion(home.querySelector("[data-home-hero]"), "hero", 14);
    bySelector("[data-home-image-motion]", home).forEach((frame) => bindImageMotion(frame, "image", 8));

    // Learner moments video: plays muted only while it is on screen.
    bySelector("[data-moment-video]", home).forEach((video) => {
      const card = video.closest(".moment-card");
      const toggle = card ? card.querySelector("[data-moment-video-toggle]") : null;
      let pausedByUser = reducedMotion;
      let inView = false;
      const render = () => {
        if (!toggle) return;
        const playing = !video.paused;
        toggle.setAttribute("aria-pressed", playing ? "false" : "true");
        toggle.setAttribute("aria-label", playing ? "Pause the video" : "Play the video");
        toggle.innerHTML = `<i data-lucide="${playing ? "pause" : "play"}" aria-hidden="true"></i>`;
        if (window.lucide) window.lucide.createIcons();
      };
      const sync = () => {
        if (inView && !pausedByUser && !document.hidden) {
          if (video.preload === "none") video.preload = "auto";
          const attempt = video.play();
          if (attempt && attempt.catch) attempt.catch(() => render());
        } else if (!video.paused) {
          video.pause();
        }
      };
      video.addEventListener("play", render);
      video.addEventListener("pause", render);
      toggle?.addEventListener("click", () => {
        pausedByUser = !video.paused ? true : false;
        if (pausedByUser) video.pause();
        else { inView = true; sync(); }
      });
      document.addEventListener("visibilitychange", sync);
      if ("IntersectionObserver" in window) {
        new IntersectionObserver((entries) => {
          entries.forEach((entry) => { inView = entry.isIntersecting; sync(); });
        }, { threshold: 0.35 }).observe(video);
      } else {
        inView = true;
        sync();
      }
      render();
    });

    // Hero slider: full-width photos that cross-fade and slowly zoom.
    const heroSlider = home.querySelector("[data-hero-slider]");
    const heroSlides = heroSlider ? bySelector("[data-hero-slide]", heroSlider) : [];
    if (heroSlider && heroSlides.length > 1) {
      const labels = bySelector("[data-hero-label]", heroSlider);
      const dots = bySelector("[data-hero-dot]", heroSlider);
      const controls = heroSlider.querySelector("[data-hero-controls]");
      const toggle = heroSlider.querySelector("[data-hero-toggle]");
      const heroDelay = 6500;
      let heroIndex = 0;
      let heroTimer = null;
      let heroPausedByUser = reducedMotion;
      let heroHeld = false;

      const showHeroSlide = (nextIndex) => {
        const target = (nextIndex + heroSlides.length) % heroSlides.length;
        if (target === heroIndex) return;
        const previous = heroSlides[heroIndex];
        previous.classList.remove("is-active");
        previous.classList.add("is-leaving");
        window.setTimeout(() => previous.classList.remove("is-leaving"), 1300);
        heroIndex = target;
        heroSlides.forEach((slide, index) => slide.classList.toggle("is-active", index === heroIndex));
        labels.forEach((label, index) => {
          label.hidden = index !== heroIndex;
          label.classList.toggle("is-active", index === heroIndex);
        });
        dots.forEach((dot, index) => dot.setAttribute("aria-current", index === heroIndex ? "true" : "false"));
        syncHeroVideos(!heroSlider.classList.contains("is-paused"));
      };
      const stopHeroTimer = () => {
        window.clearInterval(heroTimer);
        heroTimer = null;
      };
      // A video slide plays only while it is the slide on show.
      const syncHeroVideos = (shouldRun) => {
        heroSlides.forEach((slide, index) => {
          const video = slide.querySelector("[data-hero-video]");
          if (!video) return;
          if (index === heroIndex && shouldRun && !reducedMotion) {
            if (video.preload === "none") video.preload = "auto";
            const attempt = video.play();
            if (attempt && attempt.catch) attempt.catch(() => {});
          } else if (!video.paused) {
            video.pause();
          }
        });
      };
      const syncHeroTimer = () => {
        const shouldRun = !heroPausedByUser && !heroHeld && !document.hidden;
        heroSlider.classList.toggle("is-paused", !shouldRun);
        syncHeroVideos(shouldRun);
        if (shouldRun && !heroTimer) heroTimer = window.setInterval(() => showHeroSlide(heroIndex + 1), heroDelay);
        if (!shouldRun) stopHeroTimer();
      };
      const restartHeroTimer = () => {
        stopHeroTimer();
        syncHeroTimer();
      };
      const updateHeroToggle = () => {
        if (!toggle) return;
        toggle.setAttribute("aria-pressed", heroPausedByUser ? "true" : "false");
        toggle.setAttribute("aria-label", heroPausedByUser ? "Play the slideshow" : "Pause the slideshow");
        toggle.innerHTML = `<i data-lucide="${heroPausedByUser ? "play" : "pause"}" aria-hidden="true"></i>`;
        if (window.lucide) window.lucide.createIcons();
      };

      if (controls) controls.hidden = false;
      dots.forEach((dot, index) => {
        dot.setAttribute("aria-current", index === 0 ? "true" : "false");
        dot.addEventListener("click", () => {
          showHeroSlide(index);
          restartHeroTimer();
        });
      });
      heroSlider.querySelector("[data-hero-prev]")?.addEventListener("click", () => {
        showHeroSlide(heroIndex - 1);
        restartHeroTimer();
      });
      heroSlider.querySelector("[data-hero-next]")?.addEventListener("click", () => {
        showHeroSlide(heroIndex + 1);
        restartHeroTimer();
      });
      toggle?.addEventListener("click", () => {
        heroPausedByUser = !heroPausedByUser;
        updateHeroToggle();
        restartHeroTimer();
      });
      controls?.addEventListener("keydown", (event) => {
        if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
          event.preventDefault();
          showHeroSlide(heroIndex + (event.key === "ArrowRight" ? 1 : -1));
          restartHeroTimer();
        }
      });
      // The hero fills the screen, so a resting mouse does not stop it; keyboard
      // focus inside it (and the pause button) still holds the current photo.
      heroSlider.addEventListener("focusin", (event) => {
        // Only keyboard focus holds the slide; a mouse click on a dot or arrow does not.
        let keyboardFocus = true;
        try { keyboardFocus = event.target.matches(":focus-visible"); } catch (error) { keyboardFocus = true; }
        if (keyboardFocus) { heroHeld = true; syncHeroTimer(); }
      });
      heroSlider.addEventListener("focusout", (event) => {
        if (!heroSlider.contains(event.relatedTarget)) { heroHeld = false; syncHeroTimer(); }
      });
      document.addEventListener("visibilitychange", syncHeroTimer);
      // Swipe on touch screens.
      let swipeStartX = null;
      heroSlider.addEventListener("touchstart", (event) => { swipeStartX = event.touches[0].clientX; }, { passive: true });
      heroSlider.addEventListener("touchend", (event) => {
        if (swipeStartX === null) return;
        const deltaX = event.changedTouches[0].clientX - swipeStartX;
        swipeStartX = null;
        if (Math.abs(deltaX) > 50) {
          showHeroSlide(heroIndex + (deltaX < 0 ? 1 : -1));
          restartHeroTimer();
        }
      }, { passive: true });

      updateHeroToggle();
      syncHeroTimer();
    }

    const courseCarousel = home.querySelector("[data-home-course-carousel]");
    if (courseCarousel) {
      const viewport = courseCarousel.querySelector("[data-course-carousel-viewport]");
      const track = courseCarousel.querySelector("[data-course-carousel-track]");
      const slides = bySelector("[data-course-slide]", courseCarousel);
      const controls = courseCarousel.querySelector("[data-course-carousel-controls]");
      const previousButton = courseCarousel.querySelector("[data-course-carousel-prev]");
      const nextButton = courseCarousel.querySelector("[data-course-carousel-next]");
      const toggleButton = courseCarousel.querySelector("[data-course-carousel-toggle]");
      const position = courseCarousel.querySelector("[data-course-carousel-position]");
      const status = courseCarousel.querySelector("[data-course-carousel-status]");
      const selectors = bySelector("[data-course-carousel-select]", courseCarousel);

      if (viewport && track && slides.length) {
        const focusableSelector = "a, button, input, select, textarea, [tabindex]";
        let index = 0;
        let intervalId = null;
        let manuallyPaused = reducedMotion;
        let pointerInside = false;
        let focusInside = false;
        let carouselVisible = true;
        let touchStartX = null;

        const setSlideFocusable = (slide, active) => {
          if ("inert" in slide) {
            slide.inert = !active;
            return;
          }
          bySelector(focusableSelector, slide).forEach((element) => {
            if (active) {
              if (element.dataset.carouselTabindex !== undefined) {
                const previousTabindex = element.dataset.carouselTabindex;
                if (previousTabindex) element.setAttribute("tabindex", previousTabindex);
                else element.removeAttribute("tabindex");
                delete element.dataset.carouselTabindex;
              }
              return;
            }
            if (element.dataset.carouselTabindex === undefined) {
              element.dataset.carouselTabindex = element.getAttribute("tabindex") || "";
            }
            element.setAttribute("tabindex", "-1");
          });
        };

        const replaceToggleIcon = (name) => {
          if (!toggleButton) return;
          const currentIcon = toggleButton.querySelector("svg, i");
          if (currentIcon) currentIcon.replaceWith(iconElement(name));
          else toggleButton.prepend(iconElement(name));
          renderIcons();
        };

        const updatePauseControl = () => {
          if (!toggleButton) return;
          const paused = manuallyPaused;
          toggleButton.hidden = reducedMotion;
          toggleButton.setAttribute("aria-pressed", String(paused));
          courseCarousel.classList.toggle("is-paused", paused);
          toggleButton.setAttribute("aria-label", paused ? "Resume automatic course slideshow" : "Pause automatic course slideshow");
          toggleButton.setAttribute("title", paused ? "Resume automatic course slideshow" : "Pause automatic course slideshow");
          replaceToggleIcon(paused ? "play" : "pause");
        };

        const stopAutoplay = () => {
          if (intervalId !== null) {
            window.clearInterval(intervalId);
            intervalId = null;
          }
        };

        const syncAutoplay = () => {
          stopAutoplay();
          if (reducedMotion || manuallyPaused || pointerInside || focusInside || !carouselVisible || document.hidden) return;
          intervalId = window.setInterval(() => goToSlide(index + 1), 6500);
        };

        const goToSlide = (nextIndex, announceChange = false) => {
          const previousSlide = slides.find((slide) => slide.classList.contains("is-active"));
          index = (nextIndex + slides.length) % slides.length;
          if (previousSlide && previousSlide !== slides[index]) {
            // Keep the outgoing photo's pan-and-zoom running while it slides away.
            previousSlide.classList.add("is-leaving");
            window.setTimeout(() => previousSlide.classList.remove("is-leaving"), 900);
          }
          track.style.transform = `translate3d(-${index * 100}%, 0, 0)`;
          slides.forEach((slide, slideIndex) => {
            const active = slideIndex === index;
            slide.classList.toggle("is-active", active);
            slide.setAttribute("aria-hidden", String(!active));
            setSlideFocusable(slide, active);
          });
          selectors.forEach((selector, selectorIndex) => {
            const active = selectorIndex === index;
            selector.classList.toggle("is-active", active);
            selector.setAttribute("aria-current", String(active));
          });
          if (position) position.textContent = `${index + 1} of ${slides.length}`;
          if (announceChange && status) status.textContent = `${slides[index].dataset.courseLabel || "Course"} support, slide ${index + 1} of ${slides.length}.`;
        };

        courseCarousel.classList.add("is-enhanced");
        if (controls) controls.hidden = false;
        goToSlide(0);
        updatePauseControl();

        previousButton?.addEventListener("click", () => {
          goToSlide(index - 1, true);
          syncAutoplay();
        });
        nextButton?.addEventListener("click", () => {
          goToSlide(index + 1, true);
          syncAutoplay();
        });
        toggleButton?.addEventListener("click", () => {
          manuallyPaused = !manuallyPaused;
          updatePauseControl();
          syncAutoplay();
        });
        selectors.forEach((selector) => {
          selector.addEventListener("click", () => {
            goToSlide(Number(selector.dataset.courseCarouselSelect || 0), true);
            syncAutoplay();
          });
        });

        viewport.addEventListener("keydown", (event) => {
          let nextIndex = null;
          if (event.key === "ArrowLeft") nextIndex = index - 1;
          if (event.key === "ArrowRight") nextIndex = index + 1;
          if (event.key === "Home") nextIndex = 0;
          if (event.key === "End") nextIndex = slides.length - 1;
          if (nextIndex === null) return;
          event.preventDefault();
          goToSlide(nextIndex, true);
          viewport.focus();
          syncAutoplay();
        });

        viewport.addEventListener("pointerdown", (event) => {
          if (event.pointerType === "touch") touchStartX = event.clientX;
        });
        viewport.addEventListener("pointerup", (event) => {
          if (touchStartX === null || event.pointerType !== "touch") return;
          const distance = event.clientX - touchStartX;
          touchStartX = null;
          if (Math.abs(distance) < 42) return;
          goToSlide(distance > 0 ? index - 1 : index + 1, true);
          syncAutoplay();
        });
        viewport.addEventListener("pointercancel", () => { touchStartX = null; });

        courseCarousel.addEventListener("pointerenter", () => {
          pointerInside = true;
          syncAutoplay();
        });
        courseCarousel.addEventListener("pointerleave", () => {
          pointerInside = false;
          syncAutoplay();
        });
        courseCarousel.addEventListener("focusin", () => {
          focusInside = true;
          syncAutoplay();
        });
        courseCarousel.addEventListener("focusout", () => {
          window.setTimeout(() => {
            focusInside = courseCarousel.contains(document.activeElement);
            syncAutoplay();
          }, 0);
        });
        document.addEventListener("visibilitychange", syncAutoplay);

        if ("IntersectionObserver" in window) {
          const carouselObserver = new IntersectionObserver((entries) => {
            carouselVisible = entries.some((entry) => entry.isIntersecting);
            syncAutoplay();
          }, { threshold: 0.2 });
          carouselObserver.observe(courseCarousel);
        }
        syncAutoplay();
      }
    }

    const countElements = bySelector("[data-home-count]", home);
    const completeCount = (element) => {
      const target = Number(element.dataset.countTo || 0);
      const suffix = element.dataset.countSuffix || "";
      element.textContent = `${target}${suffix}`;
    };
    const animateCount = (element) => {
      const target = Number(element.dataset.countTo || 0);
      const suffix = element.dataset.countSuffix || "";
      const startedAt = performance.now();
      const duration = 700;
      const update = (now) => {
        const progress = Math.min((now - startedAt) / duration, 1);
        const eased = 1 - Math.pow(1 - progress, 3);
        element.textContent = `${Math.round(target * eased)}${suffix}`;
        if (progress < 1) requestAnimationFrame(update);
      };
      requestAnimationFrame(update);
    };

    const revealElements = bySelector("[data-home-reveal]", home);
    if (reducedMotion || !("IntersectionObserver" in window)) {
      countElements.forEach(completeCount);
      revealElements.forEach((element) => element.classList.add("is-visible"));
      return;
    }

    const revealObserver = new IntersectionObserver((entries, observer) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add("is-visible");
        observer.unobserve(entry.target);
      });
    }, { threshold: 0.14 });
    revealElements.forEach((element) => {
      element.classList.add("home-reveal");
      element.addEventListener("focusin", () => element.classList.add("is-visible"), { once: true });
      revealObserver.observe(element);
    });

    const countObserver = new IntersectionObserver((entries, observer) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        animateCount(entry.target);
        observer.unobserve(entry.target);
      });
    }, { threshold: 0.8 });
    countElements.forEach((element) => countObserver.observe(element));
  };

  initHomeExperience();

  bySelector("[data-price-calculator]").forEach((calculator) => {
    const wordsInput = calculator.querySelector("[data-word-count]");
    const pagesOutput = calculator.querySelector("[data-pages-output]");
    const totalOutput = calculator.querySelector("[data-total-output]");
    const rateOutput = calculator.querySelector("[data-rate-output]");
    const currencySelect = calculator.querySelector("[data-price-currency]");
    const ratesElement = calculator.dataset.currencyRatesId
      ? document.getElementById(calculator.dataset.currencyRatesId)
      : null;
    let currencyRates = {};
    if (ratesElement) {
      try {
        currencyRates = JSON.parse(ratesElement.textContent || "{}");
      } catch (_error) {
        currencyRates = {};
      }
    }
    const wordsPerPage = Number(calculator.dataset.wordsPerPage || 275);

    const selectedPricing = () => {
      const currency = currencySelect?.value || "GBP";
      const configured = currencyRates[currency] || {};
      return {
        rate: Number(configured.rate || calculator.dataset.pricePerPage || 12),
        symbol: configured.symbol || "\u00a3",
      };
    };

    const updatePrice = () => {
      const words = Number(wordsInput?.value || 0);
      const pages = words > 0 ? Math.round((words / wordsPerPage) * 10) / 10 : 0;
      const pricing = selectedPricing();
      const total = pages * pricing.rate;
      if (pagesOutput) pagesOutput.textContent = pages.toFixed(pages % 1 ? 1 : 0);
      if (rateOutput) rateOutput.textContent = pricing.symbol + pricing.rate.toFixed(2);
      if (totalOutput) totalOutput.textContent = pricing.symbol + total.toFixed(2);
      calculator.querySelector("[data-hidden-pages]")?.setAttribute("value", pages.toFixed(1));
      calculator.querySelector("[data-hidden-total]")?.setAttribute("value", total.toFixed(2));
    };
    wordsInput?.addEventListener("input", updatePrice);
    currencySelect?.addEventListener("change", updatePrice);
    updatePrice();
  });

  bySelector("[data-file-input]").forEach((container) => {
    const input = container.querySelector("input[type=file]");
    const label = container.querySelector("[data-file-label]");
    input?.addEventListener("change", () => {
      if (!label) return;
      const files = Array.from(input.files || []);
      label.textContent = files.length ? files.map((file) => file.name).join(", ") : "Choose files or drag them here";
    });
  });

  bySelector("[data-public-order-file-picker], [data-multi-file-picker]").forEach((picker) => {
    const input = picker.querySelector('input[type="file"]');
    const target = document.querySelector(picker.dataset.fileList || "");
    const count = document.querySelector(picker.dataset.fileCount || "");
    if (!input || !target || !count) return;

    let selectedFiles = [];
    let canSynchronizeFileList = typeof window.DataTransfer === "function";
    const canUseFormDataFallback = Boolean(input.form && input.name && window.FormDataEvent);
    let useFormDataFallback = false;

    input.setAttribute("aria-controls", target.id);
    if (picker.dataset.fileHelp) input.setAttribute("aria-describedby", picker.dataset.fileHelp);

    const inputFiles = () => Array.from(input.files || []);
    const fileKey = (file) => [file.name, file.size, file.lastModified, file.type].join(":");
    const fileExtension = (file) => {
      const name = file.name || "";
      const dotIndex = name.lastIndexOf(".");
      return dotIndex < 0 ? "" : name.slice(dotIndex + 1).toUpperCase();
    };
    const fileSize = (bytes) => {
      if (!bytes) return "0 B";
      const units = ["B", "KB", "MB", "GB"];
      const unitIndex = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
      const value = Math.round((bytes / Math.pow(1024, unitIndex)) * 10) / 10;
      return `${value} ${units[unitIndex]}`;
    };
    const fileType = (file) => {
      const extension = fileExtension(file);
      return extension ? `${extension} file` : (file.type || "File");
    };
    const syncInputFiles = () => {
      if (!canSynchronizeFileList) {
        useFormDataFallback = canUseFormDataFallback;
        return false;
      }
      try {
        const transfer = new window.DataTransfer();
        selectedFiles.forEach((file) => transfer.items.add(file));
        input.files = transfer.files;
        useFormDataFallback = false;
        return true;
      } catch (error) {
        canSynchronizeFileList = false;
        useFormDataFallback = canUseFormDataFallback;
        return false;
      }
    };
    const renderSelection = () => {
      const action = picker.hasAttribute("data-multi-file-picker") ? "submit" : "save";
      count.textContent = selectedFiles.length
        ? `${selectedFiles.length} ${selectedFiles.length === 1 ? "file" : "files"} ready to ${action}`
        : (count.dataset.emptyLabel || "No files added yet");
      target.replaceChildren();
      target.hidden = selectedFiles.length === 0;

      selectedFiles.forEach((file, index) => {
        const item = document.createElement("div");
        const icon = iconElement("file-text");
        const details = document.createElement("span");
        const filename = document.createElement("strong");
        const metadata = document.createElement("span");
        const remove = document.createElement("button");

        item.className = "public-order-file-picker__item";
        item.setAttribute("role", "listitem");
        details.className = "public-order-file-picker__details";
        filename.className = "public-order-file-picker__name";
        metadata.className = "public-order-file-picker__meta";
        filename.textContent = file.name;
        metadata.textContent = `${fileType(file)} | ${fileSize(file.size)}`;
        details.append(filename, metadata);

        remove.className = "public-order-file-picker__remove";
        remove.type = "button";
        remove.setAttribute("aria-label", `Remove ${file.name}`);
        remove.setAttribute("title", `Remove ${file.name}`);
        remove.setAttribute("aria-controls", target.id);
        remove.append(iconElement("x"));

        if (!canSynchronizeFileList && !canUseFormDataFallback) {
          remove.disabled = true;
          remove.setAttribute("aria-label", "Individual removal is unavailable in this browser. Choose files again to replace the selection.");
          remove.setAttribute("title", "Choose files again to replace the selection.");
        } else {
          remove.addEventListener("click", () => {
            const previousFiles = selectedFiles.slice();
            selectedFiles.splice(index, 1);
            if (!syncInputFiles() && !useFormDataFallback) selectedFiles = previousFiles;
            renderSelection();
          });
        }

        item.append(icon, details, remove);
        target.append(item);
      });
      renderIcons();
    };

    input.addEventListener("change", () => {
      const chosenFiles = inputFiles();
      const mergedFiles = selectedFiles.slice();
      chosenFiles.forEach((file) => {
        if (!mergedFiles.some((selected) => fileKey(selected) === fileKey(file))) mergedFiles.push(file);
      });
      selectedFiles = mergedFiles;
      if (!syncInputFiles() && !useFormDataFallback) selectedFiles = chosenFiles;
      renderSelection();
    });

    if (canUseFormDataFallback) {
      input.form.addEventListener("formdata", (event) => {
        if (!useFormDataFallback || !event.formData) return;
        event.formData.delete(input.name);
        selectedFiles.forEach((file) => event.formData.append(input.name, file, file.name));
      });
    }

    renderSelection();
  });

  bySelector("[data-password-toggle]").forEach((button) => {
    button.addEventListener("click", () => {
      const input = button.parentElement?.querySelector("input");
      if (!input) return;
      const reveal = input.type === "password";
      input.type = reveal ? "text" : "password";
      button.setAttribute("aria-label", reveal ? "Hide password" : "Show password");
      const icon = button.querySelector("svg");
      if (icon) {
        icon.replaceWith(iconElement(reveal ? "eye-off" : "eye"));
        renderIcons();
      }
    });
  });

  bySelector("[data-password-input]").forEach((input) => {
    const meter = input.parentElement?.parentElement?.querySelector("[data-password-strength]");
    input.addEventListener("input", () => {
      const value = input.value;
      let score = 0;
      if (value.length >= 12) score += 1;
      if (/[a-z]/.test(value) && /[A-Z]/.test(value)) score += 1;
      if (/\d/.test(value)) score += 1;
      if (/[^A-Za-z0-9]/.test(value)) score += 1;
      if (meter) meter.dataset.strength = String(score);
    });
  });

  bySelector("[data-portfolio-filter]").forEach((filter) => {
    const cards = bySelector("[data-portfolio-card]");
    bySelector("button", filter).forEach((button) => {
      button.addEventListener("click", () => {
        const category = button.dataset.filter || "all";
        bySelector("button", filter).forEach((entry) => entry.classList.toggle("active", entry === button));
        cards.forEach((card) => {
          card.hidden = category !== "all" && card.dataset.category !== category;
        });
      });
    });
  });

  bySelector("[data-protected-preview]").forEach((preview) => {
    preview.addEventListener("contextmenu", (event) => event.preventDefault());
    preview.addEventListener("dragstart", (event) => event.preventDefault());
  });

  bySelector("[data-document-preview-viewer]").forEach((viewer) => {
    const preview = viewer.querySelector("[data-protected-preview]");
    const level = viewer.querySelector("[data-preview-zoom-level]");
    const controls = bySelector("[data-preview-zoom]", viewer);
    if (!preview || !controls.length) return;

    let zoom = 1;
    const updateZoom = () => {
      const percentage = Math.round(zoom * 100);
      preview.style.setProperty("--preview-zoom", `${percentage}%`);
      if (level) level.textContent = `${percentage}%`;
      controls.forEach((button) => {
        button.disabled = (button.dataset.previewZoom === "out" && zoom <= 0.5)
          || (button.dataset.previewZoom === "in" && zoom >= 2)
          || (button.dataset.previewZoom === "reset" && zoom === 1);
      });
    };

    controls.forEach((button) => {
      button.addEventListener("click", () => {
        if (button.dataset.previewZoom === "in") zoom = Math.min(2, zoom + 0.25);
        else if (button.dataset.previewZoom === "out") zoom = Math.max(0.5, zoom - 0.25);
        else zoom = 1;
        updateZoom();
      });
    });
    updateZoom();
  });

  // Learning Hub course explorer. Without JavaScript every level is listed in
  // full; here each course shows one level at a time, long levels are
  // shortened until "Show all", phones get CIPD / CMI / CIPS buttons, and the
  // search box filters every unit and module code and title as you type.
  const unitExplorer = document.querySelector("[data-unit-explorer]");
  if (unitExplorer) {
    const courses = bySelector("[data-hub-course]", unitExplorer);
    const switchGroup = unitExplorer.querySelector("[data-hub-switch]");
    const switchButtons = bySelector("[data-hub-course-button]", unitExplorer);
    const searchWrap = document.querySelector("[data-hub-search-wrap]");
    const searchInput = document.querySelector("[data-hub-search]");
    const searchClear = document.querySelector("[data-hub-search-clear]");
    const searchStatus = document.querySelector("[data-hub-search-status]");
    const globalEmpty = unitExplorer.querySelector("[data-hub-empty]");

    const showLevel = (course, level) => {
      course.dataset.activeLevel = String(level);
      bySelector("[data-hub-level-panel]", course).forEach((panel) => {
        panel.hidden = panel.dataset.hubLevelPanel !== String(level);
      });
      bySelector("[data-hub-level]", course).forEach((button) => {
        button.setAttribute("aria-pressed", String(button.dataset.hubLevel === String(level)));
      });
    };

    const setCourse = (key) => {
      courses.forEach((course) => course.classList.toggle("is-current", course.dataset.hubCourse === key));
      switchButtons.forEach((button) => {
        button.setAttribute("aria-pressed", String(button.dataset.hubCourseButton === key));
      });
    };

    unitExplorer.classList.add("is-enhanced");
    if (switchGroup) switchGroup.hidden = false;
    if (searchWrap) searchWrap.hidden = false;

    courses.forEach((course) => {
      const levelGroup = course.querySelector("[data-hub-levels]");
      if (levelGroup) levelGroup.hidden = false;
      bySelector("[data-hub-more]", course).forEach((button) => {
        const panel = button.closest("[data-hub-level-panel]");
        button.hidden = false;
        // A chosen unit beyond the first rows keeps its level open.
        if (panel.querySelector(".hub-unit-item--extra .is-selected")) {
          panel.classList.add("is-expanded");
          button.setAttribute("aria-expanded", "true");
          button.textContent = button.dataset.labelLess;
        }
        button.addEventListener("click", () => {
          const expanded = panel.classList.toggle("is-expanded");
          button.setAttribute("aria-expanded", String(expanded));
          button.textContent = expanded ? button.dataset.labelLess : button.dataset.labelMore;
        });
      });
      bySelector("[data-hub-level]", course).forEach((button) => {
        button.addEventListener("click", () => showLevel(course, button.dataset.hubLevel));
      });
      showLevel(course, course.dataset.activeLevel);
    });

    const selectedCourse = courses.find((course) => course.querySelector(".hub-unit.is-selected"));
    setCourse((selectedCourse || courses[0]).dataset.hubCourse);
    switchButtons.forEach((button) => {
      button.addEventListener("click", () => setCourse(button.dataset.hubCourseButton));
    });

    const runSearch = () => {
      const query = (searchInput ? searchInput.value : "").trim().toLowerCase();
      const tokens = query.split(/\s+/).filter(Boolean);
      const searching = tokens.length > 0;
      unitExplorer.classList.toggle("is-searching", searching);
      if (searchClear) searchClear.hidden = !searching;
      let total = 0;
      courses.forEach((course) => {
        let courseMatches = 0;
        const levelGroup = course.querySelector("[data-hub-levels]");
        if (levelGroup) levelGroup.hidden = searching;
        bySelector("[data-hub-level-panel]", course).forEach((panel) => {
          let panelMatches = 0;
          bySelector("[data-hub-unit]", panel).forEach((row) => {
            const match = !searching || tokens.every((token) => row.dataset.search.includes(token));
            row.hidden = !match;
            if (match) panelMatches += 1;
          });
          const more = panel.querySelector("[data-hub-more]");
          if (more) more.hidden = searching;
          if (searching) panel.hidden = panelMatches === 0;
          courseMatches += panelMatches;
        });
        if (!searching) showLevel(course, course.dataset.activeLevel);
        const empty = course.querySelector("[data-hub-course-empty]");
        if (empty) empty.hidden = !searching || courseMatches > 0;
        course.classList.toggle("has-no-matches", searching && courseMatches === 0);
        total += searching ? courseMatches : 0;
      });
      if (globalEmpty) globalEmpty.hidden = !searching || total > 0;
      if (searchStatus) {
        searchStatus.textContent = !searching
          ? ""
          : total === 0
            ? "No units or modules match."
            : `${total} ${total === 1 ? "unit or module matches" : "units and modules match"}.`;
      }
    };

    if (searchInput) {
      searchInput.addEventListener("input", runSearch);
      searchInput.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && searchInput.value) {
          searchInput.value = "";
          runSearch();
        }
      });
    }
    if (searchClear) {
      searchClear.addEventListener("click", () => {
        searchInput.value = "";
        runSearch();
        searchInput.focus();
      });
    }
  }

  // Published articles and portfolio examples: on phones, keep "Order Now" and
  // "Contact for Help" one tap away once the hero buttons have scrolled off,
  // and step aside when the closing help panel (with the same buttons) is in
  // view. While shown, the bar is reachable by keyboard and focus scrolling
  // leaves room for it (WCAG 2.4.11 Focus Not Obscured).
  const helpBar = document.querySelector("[data-help-bar]");
  if (helpBar) {
    const heroActions = document.querySelector("[data-help-hero]");
    const helpPanel = document.querySelector("[data-help-panel]");
    const phoneQuery = window.matchMedia("(max-width: 860px)");
    let shown = null;
    let ticking = false;

    const setShown = (value) => {
      if (value === shown) return;
      shown = value;
      helpBar.classList.toggle("is-visible", value);
      document.body.classList.toggle("help-bar-visible", value);
      helpBar.toggleAttribute("inert", !value);
      root.style.scrollPaddingBottom = value ? `${helpBar.offsetHeight + 16}px` : "";
    };

    const updateHelpBar = () => {
      ticking = false;
      if (!phoneQuery.matches) {
        setShown(false);
        return;
      }
      const pastHero = heroActions
        ? heroActions.getBoundingClientRect().bottom < 0
        : window.scrollY > window.innerHeight * 0.6;
      const atPanel = helpPanel
        ? helpPanel.getBoundingClientRect().top < window.innerHeight - 40
        : false;
      setShown(pastHero && !atPanel);
    };

    const requestHelpBarUpdate = () => {
      if (ticking) return;
      ticking = true;
      window.requestAnimationFrame(updateHelpBar);
    };

    window.addEventListener("scroll", requestHelpBarUpdate, { passive: true });
    window.addEventListener("resize", requestHelpBarUpdate);
    if (typeof phoneQuery.addEventListener === "function") {
      phoneQuery.addEventListener("change", requestHelpBarUpdate);
    }
    updateHelpBar();
  }

  renderIcons();
})();
