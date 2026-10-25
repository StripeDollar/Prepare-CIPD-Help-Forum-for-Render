(() => {
  "use strict";

  const asArray = (value) => Array.isArray(value) ? value : [];
  const text = (value) => String(value || "").trim();
  const titleCase = (value) => window.titleCaseText ? window.titleCaseText(text(value)) : text(value);
  const comparable = (value) => text(value).replace(/\s+/g, " ").toLocaleLowerCase();

  const readCatalogue = (picker) => {
    const scriptId = picker.dataset.catalogueId;
    const script = scriptId ? document.getElementById(scriptId) : null;
    if (!script) return { levels: [], units: [] };

    try {
      const data = JSON.parse(script.textContent || "{}");
      return {
        levels: asArray(data.levels),
        units: asArray(data.units),
      };
    } catch (error) {
      return { levels: [], units: [] };
    }
  };

  const levelProvider = (level, select) => {
    if (level && level.provider) return text(level.provider).toUpperCase();
    const option = select.options[select.selectedIndex];
    const match = text(option && option.textContent).match(/\b(CIPD|CMI|CIPS)\b/i);
    return match ? match[1].toUpperCase() : "";
  };

  const displayUnit = (unit) => {
    const code = text(unit.code);
    const name = titleCase(unit.name);
    return code && name ? `${code} - ${name}` : name || code;
  };

  const initPicker = (picker) => {
    const providerSelect = picker.querySelector("[data-course-provider-select], select[name='course_type']");
    const levelSelect = picker.querySelector("[data-course-level-select], select[name='course_level']");
    const unitSelect = picker.querySelector("[data-course-unit-select], select[name='unit']");
    const unitEntry = picker.querySelector("[data-course-unit-entry], [data-manual-unit-name], input[name='manual_unit_name']");
    const manualCode = picker.querySelector("[data-manual-unit-code], input[name='manual_unit_code']");
    const suggestions = picker.querySelector("[data-course-unit-suggestions]");
    const status = picker.querySelector("[data-course-unit-status]");

    if (!levelSelect || !unitSelect || !unitEntry || !manualCode || !suggestions) return;

    const catalogue = readCatalogue(picker);
    const levels = catalogue.levels;
    const units = catalogue.units;
    const entryName = unitEntry.getAttribute("name") || "manual_unit_name";
    const initialUnitId = text(unitSelect.value || unitSelect.dataset.initialUnit);
    let lastLevelId = text(levelSelect.value);

    const selectedLevel = () => levels.find((level) => text(level.id) === text(levelSelect.value));
    const listedUnits = () => units.filter((unit) => text(unit.course_level_id) === text(levelSelect.value));
    const matchingEntry = (entries) => entries.find((unit) => comparable(displayUnit(unit)) === comparable(unitEntry.value));
    const updateStatus = (message) => {
      if (status) status.textContent = message;
    };

    const filterLevelsByProvider = () => {
      if (!providerSelect) return;
      const provider = text(providerSelect.value).toUpperCase();
      Array.from(levelSelect.options).forEach((option) => {
        const labelMatch = text(option.textContent).match(/\b(CIPD|CMI|CIPS)\b/i);
        const optionProvider = text(option.dataset.provider).toUpperCase() || (labelMatch ? labelMatch[1].toUpperCase() : "");
        const matches = !provider || !option.value || optionProvider === provider;
        option.hidden = !matches;
        option.disabled = !matches;
      });
      const selectedOption = levelSelect.options[levelSelect.selectedIndex];
      if (selectedOption && selectedOption.disabled) levelSelect.value = "";
    };

    const populateSuggestedUnits = (entries) => {
      const selectedValue = text(unitSelect.value || unitSelect.dataset.initialUnit);
      unitSelect.replaceChildren(new Option("", ""));
      suggestions.replaceChildren();

      entries.forEach((unit) => {
        const label = displayUnit(unit);
        unitSelect.add(new Option(label, text(unit.id)));
        const option = document.createElement("option");
        option.value = label;
        suggestions.append(option);
      });

      if (entries.some((unit) => text(unit.id) === selectedValue)) {
        unitSelect.value = selectedValue;
      }
    };

    const useSuggestedUnit = (unit) => {
      unitSelect.value = text(unit.id);
      unitEntry.value = displayUnit(unit);
      unitEntry.removeAttribute("name");
      manualCode.value = "";
    };

    const useManualUnit = ({ preserveCode = false } = {}) => {
      unitSelect.value = "";
      unitEntry.setAttribute("name", entryName);
      if (!preserveCode) manualCode.value = "";
    };

    const syncEntry = ({ preserveCode = false } = {}) => {
      const entry = matchingEntry(listedUnits());
      if (entry) {
        useSuggestedUnit(entry);
      } else {
        useManualUnit({ preserveCode });
      }
    };

    const syncLevel = ({ levelChanged = false } = {}) => {
      const entries = listedUnits();
      const currentEntryIsSuggested = Boolean(matchingEntry(entries));
      const hasManualEntry = Boolean(text(unitEntry.value)) && !currentEntryIsSuggested;

      if (levelChanged && !hasManualEntry) {
        unitEntry.value = "";
        manualCode.value = "";
      }

      populateSuggestedUnits(entries);
      unitEntry.setAttribute("list", suggestions.id);

      if (!text(levelSelect.value)) {
        useManualUnit({ preserveCode: true });
        updateStatus("Choose a course level, then select a suggestion or type the unit manually.");
        return;
      }

      if (!text(unitEntry.value) && initialUnitId) {
        const initialEntry = entries.find((unit) => text(unit.id) === initialUnitId);
        if (initialEntry) useSuggestedUnit(initialEntry);
        else useManualUnit({ preserveCode: true });
      } else {
        syncEntry({ preserveCode: hasManualEntry });
      }

      if (entries.length) {
        updateStatus("Select a suggested unit or type the unit exactly as it appears in your course materials.");
      } else {
        updateStatus("Type the unit exactly as it appears in your course materials.");
      }
    };

    levelSelect.addEventListener("change", () => {
      const provider = levelProvider(selectedLevel(), levelSelect);
      if (providerSelect && provider) {
        providerSelect.value = provider;
        filterLevelsByProvider();
      }
      const levelChanged = text(levelSelect.value) !== lastLevelId;
      lastLevelId = text(levelSelect.value);
      syncLevel({ levelChanged });
    });

    if (providerSelect) {
      providerSelect.addEventListener("change", () => {
        const previousLevel = text(levelSelect.value);
        filterLevelsByProvider();
        const levelChanged = text(levelSelect.value) !== previousLevel;
        lastLevelId = text(levelSelect.value);
        syncLevel({ levelChanged });
      });
    }

    unitEntry.addEventListener("input", () => syncEntry());
    unitEntry.addEventListener("change", () => syncEntry());
    unitEntry.closest("form")?.addEventListener("submit", () => syncEntry());

    if (providerSelect) {
      const provider = levelProvider(selectedLevel(), levelSelect);
      if (provider && !providerSelect.value) providerSelect.value = provider;
      filterLevelsByProvider();
    }
    syncLevel();
  };

  const initialize = () => document.querySelectorAll("[data-course-unit-picker]").forEach(initPicker);

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initialize);
  } else {
    initialize();
  }
})();
