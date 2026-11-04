document.querySelectorAll("[data-multi-select]").forEach((control) => {
  const all = control.querySelector("[data-select-all]");
  const options = [...control.querySelectorAll('input[name="source"]')];
  const selectionLabel = control.querySelector("[data-selection-label]");

  const sync = () => {
    const selected = options.filter((option) => option.checked);
    const everyOptionSelected =
      options.length > 0 && selected.length === options.length;
    all.checked = everyOptionSelected;
    all.indeterminate = selected.length > 0 && !everyOptionSelected;
    if (selected.length === 0) {
      selectionLabel.textContent = "Kaynak seçilmedi";
    } else if (everyOptionSelected) {
      selectionLabel.textContent = "Tüm kaynaklar";
    } else if (selected.length === 1) {
      selectionLabel.textContent = selected[0].nextElementSibling.textContent.trim();
    } else {
      selectionLabel.textContent = `${selected.length} kaynak seçildi`;
    }
  };

  all.addEventListener("change", () => {
    options.forEach((option) => {
      option.checked = all.checked;
    });
    sync();
  });
  options.forEach((option) => option.addEventListener("change", sync));
  sync();
});

document.addEventListener("click", (event) => {
  document.querySelectorAll("details.multi-select[open]").forEach((control) => {
    if (!control.contains(event.target)) {
      control.removeAttribute("open");
    }
  });
});

document.querySelectorAll("[data-calendar-toggle]").forEach((button) => {
  button.addEventListener("click", () => {
    const form = document.getElementById(button.dataset.formId);
    const filter = form?.querySelector("[data-calendar-filter]");
    if (!form || !filter) return;
    filter.disabled = !filter.disabled;
    form.requestSubmit();
  });
});

document.querySelectorAll('form[method="get"]').forEach((form) => {
  form.addEventListener("submit", () => {
    form.querySelectorAll('input[type="date"]').forEach((input) => {
      if (!input.value) input.disabled = true;
    });
  });
});

document.querySelectorAll("[data-save-filter]").forEach((saveForm) => {
  saveForm.addEventListener("submit", () => {
    const filterForm = document.getElementById(saveForm.dataset.filterFormId);
    if (!filterForm) return;

    const sourceOptions = [...filterForm.querySelectorAll('input[name="source"]')];
    const selectedSources = sourceOptions
      .filter((option) => option.checked)
      .map((option) => option.value);
    const sourceValue =
      sourceOptions.length > 0 && selectedSources.length === sourceOptions.length
        ? ""
        : selectedSources.join(",");
    saveForm.querySelector("[data-saved-sources]").value = sourceValue;

    const calendarFilter = filterForm.querySelector("[data-calendar-filter]");
    saveForm.querySelector("[data-saved-calendars]").value =
      calendarFilter && !calendarFilter.disabled ? "true" : "false";

    const eventStatus = filterForm.querySelector('select[name="event_status"]');
    saveForm.querySelector("[data-saved-event-status]").value =
      eventStatus?.value || "all";

    const dateFrom = filterForm.querySelector('input[name="date_from"]');
    const dateTo = filterForm.querySelector('input[name="date_to"]');
    saveForm.querySelector("[data-saved-date-from]").value = dateFrom?.value || "";
    saveForm.querySelector("[data-saved-date-to]").value = dateTo?.value || "";
  });
});

document.querySelectorAll("[data-scan-source-form]").forEach((form) => {
  const control = form.querySelector("[data-scan-source-select]");
  const all = control.querySelector("[data-scan-select-all]");
  const options = [...control.querySelectorAll("[data-scan-source]")];
  const label = control.querySelector("[data-scan-selection-label]");
  const hidden = form.querySelector("[data-scan-source-codes]");
  const submit = form.querySelector('button[type="submit"]');

  const sync = () => {
    const selected = options.filter((option) => option.checked);
    const everyOptionSelected =
      options.length > 0 && selected.length === options.length;
    all.checked = everyOptionSelected;
    all.indeterminate = selected.length > 0 && !everyOptionSelected;
    hidden.value = selected.map((option) => option.value).join(",");
    submit.disabled = selected.length === 0 || form.dataset.scanRunning === "true";
    if (selected.length === 0) {
      label.textContent = "Kaynak seçilmedi";
    } else if (everyOptionSelected) {
      label.textContent = "Tüm etkin kaynaklar";
    } else if (selected.length === 1) {
      label.textContent = selected[0].nextElementSibling.textContent.trim();
    } else {
      label.textContent = `${selected.length} kaynak seçildi`;
    }
  };

  all.addEventListener("change", () => {
    options.forEach((option) => {
      option.checked = all.checked;
    });
    sync();
  });
  options.forEach((option) => option.addEventListener("change", sync));
  sync();
});
