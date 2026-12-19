(function () {
  'use strict';

  function initIcons() {
    if (window.lucide && typeof window.lucide.createIcons === 'function') {
      window.lucide.createIcons({ attrs: { 'aria-hidden': 'true' } });
    }
  }

  function initSidebar() {
    var sidebar = document.querySelector('[data-dashboard-sidebar]');
    var scrim = document.querySelector('[data-dashboard-scrim]');
    var toggles = Array.prototype.slice.call(document.querySelectorAll('[data-dashboard-menu]'));
    var toggle = toggles[0];
    var tabbar = document.querySelector('.writer-tabbar');
    var closeButton = document.querySelector('[data-dashboard-close]');
    var main = document.querySelector('.dashboard-main');
    var drawerQuery = window.matchMedia('(max-width: 900px)');
    var lastFocused = null;

    if (!sidebar || !scrim || !toggle) return;

    function isOpen() { return sidebar.classList.contains('is-open'); }

    function focusableItems() {
      return Array.prototype.filter.call(
        sidebar.querySelectorAll('a[href], button:not([disabled]), input:not([disabled])'),
        function (element) { return element.offsetParent !== null; }
      );
    }

    function setOpen(open, restoreFocus) {
      if (open && !drawerQuery.matches) return;
      sidebar.classList.toggle('is-open', open);
      scrim.classList.toggle('is-visible', open);
      toggles.forEach(function (button) {
        button.setAttribute('aria-expanded', String(open));
        // Buttons with visible text (the phone tab bar "Menu") keep their own name.
        if (button.hasAttribute('aria-label')) button.setAttribute('aria-label', open ? 'Close navigation' : 'Open navigation');
      });
      document.body.classList.toggle('dashboard-menu-open', open);
      // Keep keyboard and screen-reader users inside the open drawer.
      if (main) {
        if (open) main.setAttribute('inert', '');
        else main.removeAttribute('inert');
      }
      if (tabbar) {
        if (open) tabbar.setAttribute('inert', '');
        else tabbar.removeAttribute('inert');
      }
      if (open) {
        lastFocused = document.activeElement;
        var target = sidebar.querySelector('[aria-current="page"]') || closeButton || focusableItems()[0];
        window.setTimeout(function () { if (target) target.focus(); }, 60);
      } else if (restoreFocus) {
        (lastFocused && document.contains(lastFocused) ? lastFocused : toggle).focus();
      }
    }

    toggles.forEach(function (button) {
      button.addEventListener('click', function () { lastFocused = button; setOpen(!isOpen(), true); });
    });
    if (closeButton) closeButton.addEventListener('click', function () { setOpen(false, true); });
    scrim.addEventListener('click', function () { setOpen(false, true); });
    sidebar.addEventListener('click', function (event) {
      if (event.target.closest('a') && drawerQuery.matches) setOpen(false);
    });
    document.addEventListener('keydown', function (event) {
      if (!isOpen()) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        setOpen(false, true);
      } else if (event.key === 'Tab') {
        var items = focusableItems();
        if (!items.length) return;
        var first = items[0];
        var last = items[items.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    });
    function onBreakpointChange() { if (!drawerQuery.matches) setOpen(false); }
    if (drawerQuery.addEventListener) drawerQuery.addEventListener('change', onBreakpointChange);
    else if (drawerQuery.addListener) drawerQuery.addListener(onBreakpointChange);
  }

  function readStore(key, fallback) {
    try {
      var value = window.localStorage.getItem(key);
      return value === null ? fallback : JSON.parse(value);
    } catch (error) { return fallback; }
  }

  function writeStore(key, value) {
    try { window.localStorage.setItem(key, JSON.stringify(value)); } catch (error) { /* storage unavailable */ }
  }

  // Desktop: collapse the sidebar to an icon rail; the choice is remembered.
  function initSidebarRail() {
    var railToggle = document.querySelector('[data-dashboard-rail-toggle]');
    var sidebar = document.querySelector('[data-dashboard-sidebar]');
    if (!railToggle || !sidebar) return;
    var storeKey = 'cipd.dashboard.rail';
    var tooltip = document.createElement('div');
    tooltip.className = 'dashboard-rail-tooltip';
    tooltip.setAttribute('role', 'presentation');
    tooltip.hidden = true;
    document.body.appendChild(tooltip);

    function setRail(on) {
      document.body.classList.toggle('dashboard-rail', on);
      var label = on ? 'Expand sidebar' : 'Collapse sidebar';
      railToggle.setAttribute('aria-pressed', String(on));
      railToggle.setAttribute('aria-label', label);
      railToggle.setAttribute('title', label);
      if (!on) tooltip.hidden = true;
    }

    setRail(readStore(storeKey, false) === true);
    railToggle.addEventListener('click', function () {
      var on = !document.body.classList.contains('dashboard-rail');
      setRail(on);
      writeStore(storeKey, on);
    });

    // Every row gets a readable label for the rail tooltip.
    Array.prototype.forEach.call(sidebar.querySelectorAll('.dashboard-nav__link'), function (link) {
      if (!link.getAttribute('data-nav-label')) link.setAttribute('data-nav-label', (link.textContent || '').trim());
    });

    function showTip(event) {
      var link = event.target.closest && event.target.closest('.dashboard-nav__link');
      if (!link || !document.body.classList.contains('dashboard-rail') || window.matchMedia('(max-width: 900px)').matches) return;
      var rect = link.getBoundingClientRect();
      var badge = link.querySelector('.dashboard-nav__badge');
      tooltip.textContent = link.getAttribute('data-nav-label') + (badge ? ' (' + badge.textContent.trim() + ')' : '');
      tooltip.style.left = (rect.right + 10) + 'px';
      tooltip.style.top = (rect.top + rect.height / 2) + 'px';
      tooltip.hidden = false;
    }
    function hideTip() { tooltip.hidden = true; }
    sidebar.addEventListener('mouseover', showTip);
    sidebar.addEventListener('focusin', showTip);
    sidebar.addEventListener('mouseleave', hideTip);
    sidebar.addEventListener('focusout', hideTip);
    sidebar.querySelector('.dashboard-nav') && sidebar.querySelector('.dashboard-nav').addEventListener('scroll', hideTip, { passive: true });
  }

  // Collapsible navigation groups; the group holding the current page stays open.
  function initNavGroups() {
    var groups = document.querySelectorAll('[data-nav-group]');
    if (!groups.length) return;
    var storeKey = 'cipd.dashboard.navGroups';
    var state = readStore(storeKey, {}) || {};

    function setCollapsed(group, collapsed) {
      var button = group.querySelector('[data-nav-group-toggle]');
      group.classList.toggle('is-collapsed', collapsed);
      if (button) button.setAttribute('aria-expanded', String(!collapsed));
      var existing = group.querySelector('.dashboard-nav__group-count');
      if (existing) existing.remove();
      if (collapsed && button) {
        // Summarise hidden "needs action" counts so nothing urgent is lost.
        var total = 0;
        Array.prototype.forEach.call(group.querySelectorAll('.dashboard-nav__link--attention .dashboard-nav__badge'), function (badge) {
          total += parseInt(badge.textContent, 10) || 0;
        });
        if (total) {
          var chip = document.createElement('span');
          chip.className = 'dashboard-nav__group-count';
          chip.textContent = total;
          var hidden = document.createElement('span');
          hidden.className = 'visually-hidden';
          hidden.textContent = ' (' + total + ' need action)';
          chip.appendChild(hidden);
          button.insertBefore(chip, button.lastElementChild);
        }
      }
    }

    Array.prototype.forEach.call(groups, function (group) {
      var key = group.getAttribute('data-nav-group');
      var button = group.querySelector('[data-nav-group-toggle]');
      var current = group.classList.contains('is-current');
      setCollapsed(group, !current && state[key] === true);
      if (!button) return;
      button.addEventListener('click', function () {
        var collapsed = !group.classList.contains('is-collapsed');
        setCollapsed(group, collapsed);
        state[key] = collapsed;
        writeStore(storeKey, state);
      });
    });
  }

  // Close the "New" menu on outside click or Escape.
  function initQuickCreate() {
    var menu = document.querySelector('[data-quick-create]');
    if (!menu) return;
    document.addEventListener('click', function (event) {
      if (menu.open && !menu.contains(event.target)) menu.open = false;
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && menu.open) {
        menu.open = false;
        var summary = menu.querySelector('summary');
        if (summary) summary.focus();
      }
    });
  }

  function initPricingCalculator() {
    var calculator = document.querySelector('[data-pricing-calculator]');
    if (!calculator) return;

    var wordsInput = calculator.querySelector('[data-order-words]');
    var wordsPerPageInput = calculator.querySelector('[data-words-per-page]');
    var pricePerPageInput = calculator.querySelector('[data-price-per-page]');
    var pagesOutput = calculator.querySelector('[data-calculated-pages]');
    var totalOutput = calculator.querySelector('[data-calculated-total]');
    var estimateOutput = calculator.querySelector('[data-calculated-estimate]');
    var pagesInput = calculator.querySelector('[data-calculated-pages-input]');
    var totalInput = calculator.querySelector('[data-calculated-total-input]');

    if (!wordsInput || !pagesOutput || !totalOutput) return;

    function numericValue(element, fallback) {
      if (!element) return fallback;
      var parsed = parseFloat(element.value || element.dataset.value);
      return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
    }

    function update() {
      var words = Math.max(0, parseFloat(wordsInput.value) || 0);
      var wordsPerPage = numericValue(wordsPerPageInput, 275);
      var pricePerPage = numericValue(pricePerPageInput, 12);
      var pages = words ? Math.round((words / wordsPerPage) * 10) / 10 : 0;
      var total = Math.round(pages * pricePerPage * 100) / 100;
      var pageLabel = pages === 1 ? 'page' : 'pages';

      pagesOutput.textContent = pages ? pages.toFixed(1) + ' ' + pageLabel : '0.0 pages';
      totalOutput.textContent = '\u00a3' + total.toFixed(2);
      if (estimateOutput) estimateOutput.textContent = words ? Math.round(words).toLocaleString() + ' words' : 'No word count entered';
      if (pagesInput) pagesInput.value = pages.toFixed(1);
      if (totalInput) totalInput.value = total.toFixed(2);
      calculator.dataset.calculatedPages = String(pages);
      calculator.dataset.calculatedTotal = String(total);
    }

    [wordsInput, wordsPerPageInput, pricePerPageInput].forEach(function (element) {
      if (element) element.addEventListener('input', update);
      if (element) element.addEventListener('change', update);
    });
    update();
  }

  function initFileInputs() {
    document.querySelectorAll('[data-file-input], [data-multi-file-picker]').forEach(function (source) {
      var input = source.matches('input[type="file"]') ? source : source.querySelector('input[type="file"]');
      if (!input || input.dataset.filePickerReady === 'true') return;

      var targetSelector = source.dataset.fileList || input.dataset.fileInput;
      var countSelector = source.dataset.fileCount || input.dataset.fileCount;
      var target = targetSelector ? document.querySelector(targetSelector) : null;
      var count = countSelector ? document.querySelector(countSelector) : null;
      if (!target && !count) return;

      input.dataset.filePickerReady = 'true';
      var selectedFiles = [];
      var canSynchronizeFileList = typeof window.DataTransfer === 'function';
      var canUseFormDataFallback = Boolean(input.form && input.name && window.FormDataEvent);
      var useFormDataFallback = false;

      if (target) {
        input.setAttribute('aria-controls', target.id);
      }
      if (source.dataset.fileHelp) {
        input.setAttribute('aria-describedby', source.dataset.fileHelp);
      }

      function fileKey(file) {
        return [file.name, file.size, file.lastModified, file.type].join(':');
      }

      function sameFiles(first, second) {
        if (first.length !== second.length) return false;
        return first.every(function (file, index) {
          return fileKey(file) === fileKey(second[index]);
        });
      }

      function inputFiles() {
        return Array.prototype.slice.call(input.files || []);
      }

      function fileExtension(file) {
        var filename = file.name || '';
        var dotIndex = filename.lastIndexOf('.');
        return dotIndex === -1 ? '' : filename.slice(dotIndex).toLowerCase();
      }

      function fileTypeLabel(file) {
        var extension = fileExtension(file);
        var labels = {
          '.pdf': 'PDF document',
          '.doc': 'Word document',
          '.docx': 'Word document',
          '.xls': 'Excel spreadsheet',
          '.xlsx': 'Excel spreadsheet',
          '.csv': 'CSV spreadsheet',
          '.ppt': 'PowerPoint presentation',
          '.pptx': 'PowerPoint presentation',
          '.odt': 'OpenDocument text',
          '.ods': 'OpenDocument spreadsheet',
          '.odp': 'OpenDocument presentation',
          '.txt': 'Text document',
          '.rtf': 'Rich text document',
          '.png': 'Image',
          '.jpg': 'Image',
          '.jpeg': 'Image',
          '.gif': 'Image',
          '.webp': 'Image',
          '.bmp': 'Image',
          '.tif': 'Image',
          '.tiff': 'Image',
          '.zip': 'ZIP archive'
        };
        var label = labels[extension] || 'File';
        return extension ? label + ' (' + extension.toUpperCase() + ')' : label;
      }

      function fileSizeLabel(bytes) {
        if (!bytes) return '0 B';
        var units = ['B', 'KB', 'MB', 'GB'];
        var unitIndex = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
        var value = Math.round((bytes / Math.pow(1024, unitIndex)) * 10) / 10;
        return value + ' ' + units[unitIndex];
      }

      function syncInputFiles() {
        if (!canSynchronizeFileList) {
          useFormDataFallback = canUseFormDataFallback;
          return false;
        }

        try {
          var transfer = new window.DataTransfer();
          selectedFiles.forEach(function (file) { transfer.items.add(file); });
          input.files = transfer.files;
          useFormDataFallback = false;
          return true;
        } catch (error) {
          // Some browsers expose DataTransfer but do not allow assigning FileList.
          // Keep the visible selection usable and use FormData when the browser can.
          canSynchronizeFileList = false;
          useFormDataFallback = canUseFormDataFallback;
          return false;
        }
      }

      function preserveSelectionForSubmission(fallbackFiles) {
        if (sameFiles(selectedFiles, inputFiles())) {
          useFormDataFallback = false;
          return true;
        }
        if (syncInputFiles() || useFormDataFallback) return true;

        // Without either browser capability, show exactly the files the native
        // control will submit rather than presenting a misleading file list.
        selectedFiles = fallbackFiles;
        return false;
      }

      function renderSelection() {
        if (count) {
          if (selectedFiles.length && source.dataset.readyLabel) {
            count.textContent = source.dataset.readyLabel + ' (' + selectedFiles.length + ')';
          } else if (selectedFiles.length) {
            count.textContent = selectedFiles.length + (selectedFiles.length === 1 ? ' file attached' : ' files attached');
          } else {
            count.textContent = count.dataset.emptyLabel || 'No files attached yet';
          }
        }
        if (!target) return;

        target.innerHTML = '';
        target.hidden = selectedFiles.length === 0;
        selectedFiles.forEach(function (file, index) {
          var item = document.createElement('div');
          var icon = document.createElement('i');
          var label = document.createElement('span');
          var remove = document.createElement('button');

          item.className = 'file-list__item';
          item.setAttribute('role', 'listitem');
          icon.setAttribute('data-lucide', 'file-text');
          icon.setAttribute('aria-hidden', 'true');
          if (source.dataset.fileDetails === 'true') {
            var filename = document.createElement('strong');
            var metadata = document.createElement('span');

            label.className = 'submission-file-picker__file-details';
            filename.className = 'submission-file-picker__file-name';
            metadata.className = 'submission-file-picker__file-meta';
            filename.textContent = file.name;
            metadata.textContent = fileTypeLabel(file) + ' | ' + fileSizeLabel(file.size);
            label.appendChild(filename);
            label.appendChild(metadata);
          } else {
            label.textContent = file.name + ' (' + fileSizeLabel(file.size) + ')';
          }
          remove.className = 'file-list__remove';
          remove.type = 'button';
          remove.setAttribute('aria-label', 'Remove ' + file.name);
          remove.setAttribute('title', 'Remove ' + file.name);
          if (target.id) remove.setAttribute('aria-controls', target.id);
          remove.innerHTML = '<i data-lucide="x"></i>';
          if (!canSynchronizeFileList && !canUseFormDataFallback) {
            remove.disabled = true;
            remove.setAttribute('aria-label', 'Individual removal is unavailable in this browser. Choose files again to replace the selection.');
            remove.setAttribute('title', 'Choose files again to replace the selection.');
          } else {
            remove.addEventListener('click', function () {
              var previousFiles = selectedFiles.slice();
              selectedFiles.splice(index, 1);
              if (!syncInputFiles() && !useFormDataFallback) {
                selectedFiles = previousFiles;
              }
              renderSelection();
            });
          }

          item.appendChild(icon);
          item.appendChild(label);
          item.appendChild(remove);
          target.appendChild(item);
        });
        initIcons();
      }

      input.addEventListener('change', function () {
        var chosenFiles = inputFiles();
        var mergedFiles = selectedFiles.slice();
        chosenFiles.forEach(function (file) {
          var alreadySelected = mergedFiles.some(function (selected) { return fileKey(selected) === fileKey(file); });
          if (!alreadySelected) mergedFiles.push(file);
        });
        selectedFiles = mergedFiles;
        preserveSelectionForSubmission(chosenFiles);
        renderSelection();
      });

      if (canUseFormDataFallback) {
        input.form.addEventListener('formdata', function (event) {
          if (!useFormDataFallback || !event.formData) return;
          event.formData['delete'](input.name);
          selectedFiles.forEach(function (file) {
            event.formData.append(input.name, file, file.name);
          });
        });
      }

      renderSelection();
    });
  }

  function initSettingsTabs() {
    var controls = document.querySelectorAll('[data-settings-tab]');
    if (!controls.length) return;

    controls.forEach(function (control) {
      control.addEventListener('click', function () {
        var target = control.dataset.settingsTab;
        controls.forEach(function (button) {
          var selected = button === control;
          button.classList.toggle('is-active', selected);
          button.setAttribute('aria-selected', String(selected));
        });
        document.querySelectorAll('[data-settings-pane]').forEach(function (pane) {
          pane.hidden = pane.dataset.settingsPane !== target;
        });
      });
    });
  }

  function initStarRatings() {
    document.querySelectorAll('[data-star-rating]').forEach(function (component) {
      var input = component.querySelector('input[name="rating"]');
      var stars = Array.prototype.slice.call(component.querySelectorAll('[data-rating-value]'));
      if (!input || !stars.length) return;

      function normalizedRating(value) {
        var rating = Number(value);
        return Number.isInteger(rating) && rating >= 1 && rating <= stars.length ? rating : 0;
      }

      function focusRating(rating) {
        var star = stars.find(function (candidate) {
          return Number(candidate.dataset.ratingValue) === rating;
        });
        if (star) star.focus();
      }

      function render(value) {
        var rating = normalizedRating(value);
        stars.forEach(function (star, index) {
          var starRating = Number(star.dataset.ratingValue);
          star.classList.toggle('is-selected', starRating <= rating);
          star.setAttribute('aria-checked', String(starRating === rating));
          star.tabIndex = starRating === (rating || 1) ? 0 : -1;
          star.setAttribute('aria-posinset', String(index + 1));
          star.setAttribute('aria-setsize', String(stars.length));
        });
      }

      function setRating(value) {
        input.value = String(normalizedRating(value));
        render(input.value);
      }

      stars.forEach(function (star) {
        star.addEventListener('click', function () {
          setRating(star.dataset.ratingValue);
        });
        star.addEventListener('keydown', function (event) {
          var current = normalizedRating(input.value) || 1;
          var next = current;
          if (event.key === 'ArrowRight' || event.key === 'ArrowUp') next = Math.min(stars.length, current + 1);
          if (event.key === 'ArrowLeft' || event.key === 'ArrowDown') next = Math.max(1, current - 1);
          if (event.key === 'Home') next = 1;
          if (event.key === 'End') next = stars.length;
          if (next === current && !['ArrowRight', 'ArrowUp', 'ArrowLeft', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
          event.preventDefault();
          setRating(next);
          focusRating(next);
        });
      });

      render(input.value);
    });
  }

  function initMessages() {
    var conversations = document.querySelectorAll('[data-conversation]');
    var list = document.querySelector('[data-conversation-list]');
    var activeName = document.querySelector('[data-active-conversation-name]');
    var backButton = document.querySelector('[data-message-back]');
    if (!conversations.length || !list) return;

    conversations.forEach(function (conversation) {
      conversation.addEventListener('click', function (event) {
        conversations.forEach(function (item) { item.classList.toggle('is-active', item === conversation); });
        if (activeName) activeName.textContent = conversation.dataset.conversationName || 'Conversation';
        if (window.matchMedia('(max-width: 680px)').matches) list.classList.add('is-hidden-mobile');
      });
    });
    if (backButton) backButton.addEventListener('click', function () { list.classList.remove('is-hidden-mobile'); });

    document.querySelectorAll('[data-message-composer]').forEach(function (composer) {
      composer.addEventListener('keydown', function (event) {
        if (event.key === 'Enter' && !event.shiftKey) {
          event.preventDefault();
          var form = composer.closest('form');
          if (form) form.requestSubmit();
        }
      });
    });
  }

  function initFilterReset() {
    document.querySelectorAll('[data-filter-reset]').forEach(function (button) {
      button.addEventListener('click', function () {
        var form = button.closest('form');
        if (form) form.reset();
      });
    });
  }

  // Deadline countdowns.  Times come from the server's clock, not the
  // visitor's device: the page carries the server time it was rendered at,
  // and every live-count response (its Date header) refreshes the offset.
  // Each tick recomputes from the fixed deadline, so a sleeping phone or a
  // background tab shows the right time as soon as it wakes.
  // Stage thresholds match orders/deadlines.py.
  var DEADLINE_STAGES = [
    { key: 'overdue', label: 'Overdue', below: 0 },
    { key: 'urgent', label: 'Urgent', below: 6 * 3600 },
    { key: 'soon', label: 'Due soon', below: 24 * 3600 },
    { key: 'ok', label: 'On track', below: Infinity }
  ];
  var MILESTONES = [24 * 3600, 3600, 0];

  window.CIPDClock = window.CIPDClock || {
    offset: 0,
    now: function () { return Date.now() + this.offset; },
    syncFrom: function (serverMs) {
      if (Number.isFinite(serverMs)) this.offset = serverMs - Date.now();
    }
  };

  function initServerClock() {
    var holder = document.querySelector('[data-server-now]');
    if (holder) window.CIPDClock.syncFrom(parseInt(holder.getAttribute('data-server-now'), 10) * 1000 + 500);
  }

  function deadlineStage(seconds) {
    for (var i = 0; i < DEADLINE_STAGES.length; i++) {
      if (seconds < DEADLINE_STAGES[i].below) return DEADLINE_STAGES[i];
    }
    return DEADLINE_STAGES[DEADLINE_STAGES.length - 1];
  }

  function pad2(value) { return String(value).padStart(2, '0'); }

  function formatRemaining(seconds) {
    var overdue = seconds < 0;
    var total = Math.abs(seconds);
    var days = Math.floor(total / 86400);
    var hours = Math.floor((total % 86400) / 3600);
    var minutes = Math.floor((total % 3600) / 60);
    var secs = total % 60;
    var text;
    if (overdue) {
      text = days ? days + 'd ' + hours + 'h' : (hours ? hours + 'h ' + pad2(minutes) + 'm' : Math.max(minutes, 1) + 'm');
      return 'Overdue by ' + text;
    }
    if (days) text = days + 'd ' + pad2(hours) + 'h ' + pad2(minutes) + 'm';
    else text = pad2(hours) + 'h ' + pad2(minutes) + 'm ' + pad2(secs) + 's';
    return text + ' left';
  }

  function deadlineAnnouncer() {
    var region = document.getElementById('deadline-announcer');
    if (!region) {
      region = document.createElement('div');
      region.id = 'deadline-announcer';
      region.className = 'visually-hidden';
      region.setAttribute('aria-live', 'polite');
      region.setAttribute('aria-atomic', 'true');
      document.body.appendChild(region);
    }
    return region;
  }

  function milestoneText(name, milestone) {
    if (milestone === 0) return name + ': the deadline has passed.';
    if (milestone === 3600) return name + ': less than 1 hour left.';
    return name + ': less than 24 hours left.';
  }

  function initDeadlineCountdowns() {
    var timers = [];
    document.querySelectorAll('[data-deadline-countdown]').forEach(function (element) {
      var deadline = Date.parse(element.getAttribute('data-deadline-countdown') || '');
      var text = element.querySelector('[data-countdown-text]');
      var stageText = element.querySelector('[data-countdown-stage]');
      var box = element.closest('.deadline');
      if (!Number.isFinite(deadline) || !text) return;
      timers.push({
        deadline: deadline,
        text: text,
        stageText: stageText,
        box: box,
        name: element.getAttribute('data-deadline-name') || 'Deadline',
        announce: element.hasAttribute('data-deadline-announce'),
        last: null
      });
    });
    if (!timers.length) return;

    function update() {
      var now = window.CIPDClock.now();
      timers.forEach(function (timer) {
        var seconds = Math.floor((timer.deadline - now) / 1000);
        var stage = deadlineStage(seconds);
        var label = formatRemaining(seconds);
        if (timer.text.textContent !== label) timer.text.textContent = label;
        if (timer.stageText && timer.stageText.textContent !== stage.label) timer.stageText.textContent = stage.label;
        if (timer.box) {
          DEADLINE_STAGES.forEach(function (item) {
            timer.box.classList.toggle('deadline--' + item.key, item.key === stage.key);
          });
        }
        // Speak only when a milestone is crossed while the page is open,
        // never every second.
        if (timer.announce && timer.last !== null) {
          MILESTONES.forEach(function (milestone) {
            if (timer.last >= milestone && seconds < milestone) {
              deadlineAnnouncer().textContent = milestoneText(timer.name, milestone);
            }
          });
        }
        timer.last = seconds;
      });
    }

    update();
    window.setInterval(update, 1000);
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) update();
    });
  }

  // Show deadline dates in the visitor's own time zone, keeping the UK time
  // the site works in on hover.
  function initLocalTimes() {
    if (!window.Intl || !Intl.DateTimeFormat) return;
    var zone;
    try { zone = Intl.DateTimeFormat().resolvedOptions().timeZone; } catch (error) { return; }
    var format = new Intl.DateTimeFormat(undefined, {
      day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false, timeZoneName: 'short'
    });
    document.querySelectorAll('time[data-local-time]').forEach(function (element) {
      var when = Date.parse(element.getAttribute('datetime') || '');
      if (!Number.isFinite(when)) return;
      var original = element.textContent.trim();
      if (zone === 'Europe/London') {
        element.title = 'UK time';
        return;
      }
      element.textContent = format.format(new Date(when));
      element.title = 'UK time: ' + original;
    });
  }

  // Deadline inputs that need notice: block times sooner than allowed.
  function initMinimumDeadlines() {
    document.querySelectorAll('input[type="datetime-local"][data-min-hours]').forEach(function (input) {
      var hours = parseFloat(input.getAttribute('data-min-hours'));
      if (!Number.isFinite(hours)) return;
      var earliest = new Date(Date.now() + hours * 3600 * 1000);
      var local = new Date(earliest.getTime() - earliest.getTimezoneOffset() * 60000);
      input.min = local.toISOString().slice(0, 16);
    });
  }

  // Live alerts: check unread totals in the background, then ring the bell,
  // play a short chime, pop up a notice and update every badge in place.
  function initLiveAlerts() {
    var shell = document.querySelector('[data-live-alerts]');
    if (!shell || !shell.getAttribute('data-live-url') || !window.fetch) return;

    // Inbox kinds ring the bell and pop up a notice. Area kinds only update
    // their sidebar badge, because each of those updates also arrives as a
    // notification and would otherwise be announced twice.
    var INBOX_KINDS = ['messages', 'notifications', 'quotes', 'contacts'];
    var KINDS = INBOX_KINDS.concat(['complaints', 'payment_notices', 'payments', 'payouts', 'bids']);
    var WORDS = {
      messages: ['new message', 'new messages'],
      notifications: ['new notification', 'new notifications'],
      quotes: ['new quote request', 'new quote requests'],
      contacts: ['new contact enquiry', 'new contact enquiries']
    };
    var OPEN_LABELS = { messages: 'Open Messages', notifications: 'Open Notifications', quotes: 'Open Quote Requests', contacts: 'Open Contact Enquiries' };
    var ICONS = { messages: 'message-square', notifications: 'bell-ring', quotes: 'file-question', contacts: 'mail' };
    var SOUND_KEY = 'cipd.dashboard.sound';
    var CHIME_KEY = 'cipd.dashboard.lastChime';
    var VISIBLE_DELAY = 20000;
    var HIDDEN_DELAY = 60000;
    var url = shell.getAttribute('data-live-url');
    var counts = {};
    var baseTitle = document.title.replace(/^\(\d+\)\s+/, '');
    var timer = null;
    var failures = 0;
    var stopped = false;
    var audioContext = null;

    KINDS.forEach(function (kind) {
      counts[kind] = parseInt(shell.getAttribute('data-live-' + kind), 10) || 0;
    });

    // ----- Sound -----
    function soundOn() { return readStore(SOUND_KEY, true) !== false; }

    function getAudio() {
      var AudioCtor = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtor) return null;
      if (!audioContext) {
        try { audioContext = new AudioCtor(); } catch (error) { return null; }
      }
      if (audioContext.state === 'suspended' && audioContext.resume) audioContext.resume();
      return audioContext;
    }

    // Browsers only allow sound after the person has interacted with the page.
    function unlockAudio() {
      getAudio();
      document.removeEventListener('pointerdown', unlockAudio, true);
      document.removeEventListener('keydown', unlockAudio, true);
    }
    document.addEventListener('pointerdown', unlockAudio, true);
    document.addEventListener('keydown', unlockAudio, true);

    function playChime(force) {
      if (!force && !soundOn()) return false;
      // Several open tabs should not all chime for the same arrival.
      var now = Date.now();
      if (!force && now - (readStore(CHIME_KEY, 0) || 0) < 4000) return false;
      var ctx = getAudio();
      if (!ctx || ctx.state !== 'running') return false;
      writeStore(CHIME_KEY, now);
      var start = ctx.currentTime + 0.02;
      [[880, 0], [1318.5, 0.16]].forEach(function (note) {
        var osc = ctx.createOscillator();
        var gain = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.value = note[0];
        var t = start + note[1];
        gain.gain.setValueAtTime(0.0001, t);
        gain.gain.exponentialRampToValueAtTime(0.16, t + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.55);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(t);
        osc.stop(t + 0.6);
      });
      return true;
    }

    var soundToggle = document.querySelector('[data-live-sound-toggle]');
    function renderSoundToggle() {
      if (!soundToggle) return;
      var on = soundOn();
      soundToggle.setAttribute('aria-pressed', on ? 'true' : 'false');
      soundToggle.setAttribute('title', on ? 'Alert sound is on' : 'Alert sound is off');
    }
    if (soundToggle) {
      renderSoundToggle();
      soundToggle.addEventListener('click', function () {
        var next = !soundOn();
        writeStore(SOUND_KEY, next);
        renderSoundToggle();
        if (next) playChime(true);
        announce(next ? 'Alert sound turned on.' : 'Alert sound turned off.');
      });
    }

    // ----- Badges -----
    function updateBadge(link, count) {
      var isHeader = link.classList.contains('icon-button');
      var badgeClass = isHeader ? 'icon-button__badge' : 'dashboard-nav__badge';
      var badge = link.querySelector('.' + badgeClass);
      var label = link.getAttribute('data-live-label') || '';
      var suffix = link.getAttribute('data-live-suffix') || 'unread';
      if (count > 0) {
        if (!badge) {
          badge = document.createElement('span');
          badge.className = badgeClass;
          badge.setAttribute('aria-hidden', 'true');
          link.appendChild(badge);
        }
        if (badge.textContent !== String(count)) {
          badge.textContent = String(count);
          badge.classList.remove('is-bumped');
          void badge.offsetWidth;
          badge.classList.add('is-bumped');
        }
        link.setAttribute('aria-label', label + ', ' + count + ' ' + suffix);
        if (isHeader) link.setAttribute('title', label + ', ' + count + ' ' + suffix);
      } else {
        if (badge) badge.parentNode.removeChild(badge);
        if (isHeader) {
          link.setAttribute('aria-label', label);
          link.setAttribute('title', label);
        } else {
          link.removeAttribute('aria-label');
        }
      }
    }

    function applyCounts() {
      KINDS.forEach(function (kind) {
        Array.prototype.forEach.call(document.querySelectorAll('[data-live-count="' + kind + '"]'), function (link) {
          updateBadge(link, counts[kind]);
        });
      });
      var total = 0;
      INBOX_KINDS.forEach(function (kind) { total += counts[kind]; });
      document.title = total > 0 ? '(' + total + ') ' + baseTitle : baseTitle;
    }

    // ----- Bell and pop-up -----
    function ringBell() {
      var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      Array.prototype.forEach.call(document.querySelectorAll('[data-live-bell]'), function (bell) {
        bell.classList.remove('is-ringing');
        void bell.offsetWidth;
        bell.classList.add(reduce ? 'is-alerted' : 'is-ringing');
        window.setTimeout(function () { bell.classList.remove('is-ringing', 'is-alerted'); }, 2600);
      });
    }

    var region = document.createElement('div');
    region.className = 'live-toasts';
    region.setAttribute('aria-live', 'polite');
    region.setAttribute('aria-relevant', 'additions');
    document.body.appendChild(region);

    var announcer = document.createElement('div');
    announcer.className = 'visually-hidden';
    announcer.setAttribute('aria-live', 'polite');
    document.body.appendChild(announcer);
    function announce(text) {
      announcer.textContent = '';
      window.setTimeout(function () { announcer.textContent = text; }, 60);
    }

    function el(tag, className, text) {
      var node = document.createElement(tag);
      if (className) node.className = className;
      if (text) node.textContent = text;
      return node;
    }

    function dismiss(toast) {
      if (!toast.parentNode) return;
      toast.classList.add('is-leaving');
      window.setTimeout(function () { if (toast.parentNode) toast.parentNode.removeChild(toast); }, 220);
    }

    function showToast(items, latestTitle) {
      var toast = el('div', 'live-toast');
      toast.setAttribute('role', 'status');
      var icon = el('span', 'live-toast__icon');
      icon.innerHTML = '<i data-lucide="' + ICONS[items[0].kind] + '" aria-hidden="true"></i>';
      var body = el('div', 'live-toast__body');
      var single = items.length === 1;
      var titleCase = window.titleCaseText || function (value) { return value; };
      body.appendChild(el('p', 'live-toast__title', single ? titleCase(items[0].text) : 'New Activity'));
      var list = el('ul', 'live-toast__list');
      items.forEach(function (item) {
        var li = el('li');
        var link = el('a', null, single ? OPEN_LABELS[item.kind] : titleCase(item.text));
        link.href = shell.getAttribute('data-live-' + item.kind + '-url') || '#';
        if (item.kind === 'notifications' && latestTitle) {
          link.appendChild(el('span', 'live-toast__detail', latestTitle));
        }
        li.appendChild(link);
        list.appendChild(li);
      });
      body.appendChild(list);
      var close = el('button', 'live-toast__close');
      close.type = 'button';
      close.setAttribute('aria-label', 'Dismiss alert');
      close.innerHTML = '<i data-lucide="x" aria-hidden="true"></i>';
      close.addEventListener('click', function () { dismiss(toast); });
      toast.appendChild(icon);
      toast.appendChild(body);
      toast.appendChild(close);
      region.appendChild(toast);
      while (region.children.length > 3) region.removeChild(region.firstChild);
      initIcons();

      // Stay on screen while the pointer or keyboard focus is on the notice.
      var hideTimer = null;
      function schedule() { hideTimer = window.setTimeout(function () { dismiss(toast); }, 9000); }
      function hold() { window.clearTimeout(hideTimer); }
      toast.addEventListener('mouseenter', hold);
      toast.addEventListener('focusin', hold);
      toast.addEventListener('mouseleave', schedule);
      toast.addEventListener('focusout', function (event) { if (!toast.contains(event.relatedTarget)) schedule(); });
      schedule();
    }

    function describe(kind, amount) {
      return amount + ' ' + WORDS[kind][amount === 1 ? 0 : 1];
    }

    // ----- Polling -----
    function schedule(delay) {
      window.clearTimeout(timer);
      if (stopped) return;
      timer = window.setTimeout(check, delay);
    }

    function nextDelay() {
      var delay = document.hidden ? HIDDEN_DELAY : VISIBLE_DELAY;
      return failures ? Math.min(delay * Math.pow(2, failures), 300000) : delay;
    }

    function check() {
      window.fetch(url, {
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { 'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest' }
      }).then(function (response) {
        // Keep countdowns on the server's clock.  The Date header is whole
        // seconds, so only a clear drift (over 2s) moves the offset.
        var serverDate = Date.parse(response.headers.get('Date') || '');
        if (Number.isFinite(serverDate) && window.CIPDClock) {
          var offset = serverDate + 500 - Date.now();
          if (Math.abs(offset - window.CIPDClock.offset) > 2000) window.CIPDClock.offset = offset;
        }
        var type = response.headers.get('Content-Type') || '';
        // Signed out (redirected to a login page) or no longer allowed: stop quietly.
        if (response.redirected || response.status === 401 || response.status === 403 || type.indexOf('application/json') === -1) {
          stopped = true;
          return null;
        }
        if (!response.ok) throw new Error('HTTP ' + response.status);
        return response.json();
      }).then(function (data) {
        if (!data) return;
        failures = 0;
        var arrivals = [];
        KINDS.forEach(function (kind) {
          var value = parseInt(data[kind], 10) || 0;
          if (value > counts[kind] && INBOX_KINDS.indexOf(kind) !== -1) {
            arrivals.push({ kind: kind, text: describe(kind, value - counts[kind]) });
          }
          counts[kind] = value;
        });
        applyCounts();
        if (arrivals.length) {
          ringBell();
          playChime(false);
          showToast(arrivals, data.latest_notification || '');
          shell.dispatchEvent(new CustomEvent('dashboard:live-alert', { bubbles: true, detail: { arrivals: arrivals, counts: data } }));
        }
      }).catch(function () {
        failures = Math.min(failures + 1, 4);
      }).then(function () {
        schedule(nextDelay());
      });
    }

    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && !stopped) schedule(500);
    });
    applyCounts();
    schedule(nextDelay());

    // Exposed for manual checks in the browser console.
    window.cipdLiveAlerts = { check: check, chime: function () { return playChime(true); } };
  }

  // Phones: the order filters fold away behind one button so results show first.
  function initCollapsibleFilters() {
    var toggles = document.querySelectorAll('[data-filters-toggle]');
    if (!toggles.length) return;
    var phone = window.matchMedia('(max-width: 680px)');
    document.documentElement.classList.add('has-collapsible-filters');
    Array.prototype.forEach.call(toggles, function (toggle) {
      var form = document.getElementById(toggle.getAttribute('aria-controls'));
      if (!form) return;
      function set(open) {
        form.classList.toggle('is-open', open);
        toggle.setAttribute('aria-expanded', String(open));
      }
      set(form.hasAttribute('data-filters-active') || !phone.matches);
      toggle.addEventListener('click', function () { set(!form.classList.contains('is-open')); });
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    initIcons();
    initSidebar();
    initSidebarRail();
    initNavGroups();
    initQuickCreate();
    initPricingCalculator();
    initFileInputs();
    initSettingsTabs();
    initStarRatings();
    initMessages();
    initFilterReset();
    initServerClock();
    initLocalTimes();
    initMinimumDeadlines();
    initDeadlineCountdowns();
    initLiveAlerts();
    initCollapsibleFilters();
    initConfirmForms();
  });

  // Ask before destructive actions such as removing a review.
  function initConfirmForms() {
    document.addEventListener('submit', function (event) {
      var form = event.target;
      if (!form.matches || !form.matches('form[data-confirm]')) return;
      if (!window.confirm(form.getAttribute('data-confirm'))) event.preventDefault();
    });
  }
}());
