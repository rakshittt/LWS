"use strict";

const preview = document.getElementById("product-preview");
if (preview) {
  const buttons = document.querySelectorAll("button[data-preview]");
  const open = document.getElementById("expand-preview");
  buttons.forEach((button) => button.addEventListener("click", () => {
    if (button.getAttribute("aria-pressed") === "true") return;
    buttons.forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
    const next = new URL(preview.src, location.origin);
    next.searchParams.set("view", button.dataset.preview);
    preview.src = next.pathname + next.search;
    const expand = new URL("/console", location.origin);
    next.searchParams.forEach((value, key) => expand.searchParams.set(key, value));
    open.href = expand.pathname + expand.search;
  }));
}

const langSelect = document.getElementById("docs-lang");
if (langSelect) {
  const blocks = document.querySelectorAll("[data-lang]");
  const showLanguage = () => {
    blocks.forEach((block) => { block.hidden = block.dataset.lang !== langSelect.value; });
  };
  langSelect.addEventListener("change", showLanguage);
  showLanguage();
}

if (navigator.clipboard) {
  document.querySelectorAll(".docs-content pre").forEach((block) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "copy";
    button.textContent = "Copy";
    button.setAttribute("aria-label", "Copy code");
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(block.querySelector("code").textContent);
        button.textContent = "Copied";
      } catch {
        button.textContent = "Select code";
      }
      setTimeout(() => { button.textContent = "Copy"; }, 1800);
    });
    block.append(button);
  });
}

const providerDirectory = document.getElementById("provider-directory");
if (providerDirectory) {
  const field = document.getElementById("provider-search");
  const filters = Array.from(document.querySelectorAll("button[data-provider-filter]"));
  const providers = Array.from(providerDirectory.querySelectorAll("[data-provider]"));
  let selected = "all";
  const updateDirectory = () => {
    const query = field.value.trim().toLowerCase();
    let matches = 0;
    for (const provider of providers) {
      provider.hidden = (selected !== "all" && provider.dataset.kind !== selected)
        || !provider.dataset.provider.toLowerCase().includes(query);
      if (!provider.hidden) matches++;
    }
    document.getElementById("provider-empty").hidden = matches > 0;
    document.getElementById("provider-result").textContent = matches + (matches === 1 ? " provider" : " providers");
  };
  field.addEventListener("input", updateDirectory);
  for (const button of filters) {
    button.addEventListener("click", () => {
      selected = button.dataset.providerFilter;
      filters.forEach((option) => option.setAttribute("aria-pressed", String(option === button)));
      updateDirectory();
    });
  }
  if (navigator.clipboard) {
    providerDirectory.querySelectorAll("[data-copy-text]").forEach((button) => {
      button.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(button.dataset.copyText);
          button.textContent = "Copied";
        } catch {
          button.textContent = "Select URL";
        }
        setTimeout(() => { button.textContent = "Copy"; }, 1800);
      });
    });
  } else {
    providerDirectory.querySelectorAll("[data-copy-text]").forEach((button) => { button.hidden = true; });
  }
}
