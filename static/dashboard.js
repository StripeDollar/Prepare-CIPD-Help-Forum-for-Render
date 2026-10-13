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
    var toggle = document.querySelector('[data-dashboard-menu]');

    if (!sidebar || !scrim || !toggle) return;

    function setOpen(open) {
      sidebar.classList.toggle('is-open', open);
      scrim.classList.toggle('is-visible', open);
      toggle.setAttribute('aria-expanded', String(open));
      document.body.classList.toggle('dashboard-menu-open', open);
    }

    toggle.addEventListener('click', function () {
      setOpen(!sidebar.classList.contains('is-open'));
    });
    scrim.addEventListener('click', function () { setOpen(false); });
    sidebar.addEventListener('click', function (event) {
      if (event.target.closest('a') && window.matchMedia('(max-width: 900px)').matches) {
        setOpen(false);
      }
    });
    window.addEventListener('resize', function () {
      if (!window.matchMedia('(max-width: 900px)').matches) setOpen(false);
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

  function initDeadlineCountdowns() {
    document.querySelectorAll('[data-deadline-countdown]').forEach(function (element) {
      var deadline = Date.parse(element.dataset.deadlineCountdown || '');
      if (!Number.isFinite(deadline)) {
        element.textContent = 'Countdown unavailable';
        return;
      }

      function pad(value) {
        return String(value).padStart(2, '0');
      }

      function update() {
        var secondsRemaining = Math.floor((deadline - Date.now()) / 1000);
        var overdue = secondsRemaining < 0;
        var seconds = Math.abs(secondsRemaining);
        var days = Math.floor(seconds / 86400);
        var hours = Math.floor((seconds % 86400) / 3600);
        var minutes = Math.floor((seconds % 3600) / 60);
        var remainder = seconds % 60;
        element.textContent = (overdue ? 'Overdue by ' : 'Time remaining: ') +
          pad(days) + 'd ' + pad(hours) + 'h ' + pad(minutes) + 'm ' + pad(remainder) + 's';
        element.classList.toggle('deadline-countdown--overdue', overdue);
        element.classList.toggle('deadline-countdown--urgent', !overdue && secondsRemaining <= 86400);
      }

      update();
      window.setInterval(update, 1000);
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    initIcons();
    initSidebar();
    initPricingCalculator();
    initFileInputs();
    initSettingsTabs();
    initStarRatings();
    initMessages();
    initFilterReset();
    initDeadlineCountdowns();
  });
}());
