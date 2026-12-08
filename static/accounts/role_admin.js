(function () {
  "use strict";

  function initializeRolePermissionEditor() {
    const form = document.querySelector("#role_form, form.change-form");
    if (!form) return;

    const groups = Array.from(form.querySelectorAll("fieldset")).filter((fieldset) =>
      fieldset.querySelector('input[type="checkbox"][name^="cap__"], input[type="checkbox"][name^="act__"]')
    );
    if (!groups.length) return;

    const toolbar = document.createElement("div");
    toolbar.className = "role-permission-toolbar";
    const search = document.createElement("input");
    search.type = "search";
    search.className = "role-permission-search";
    search.placeholder = "Найти возможность…";
    search.setAttribute("aria-label", "Найти возможность");
    toolbar.appendChild(search);
    groups[0].parentNode.insertBefore(toolbar, groups[0]);

    const rowFor = (checkbox) =>
      checkbox.closest("div.flex.flex-col.gap-2.py-2") ||
      checkbox.closest(".form-row, .fieldBox") ||
      checkbox.parentElement;

    groups.forEach((fieldset) => {
      const checkboxes = Array.from(
        fieldset.querySelectorAll('input[type="checkbox"][name^="cap__"], input[type="checkbox"][name^="act__"]')
      );
      const legend = fieldset.querySelector("legend, h2");
      const heading = legend ? legend.textContent.trim() : "Раздел";
      const actions = document.createElement("div");
      actions.className = "role-permission-group-actions";

      const count = document.createElement("span");
      count.className = "role-permission-count";
      count.setAttribute("aria-live", "polite");

      const makeButton = (label, checked) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "role-permission-action";
        button.textContent = label;
        button.addEventListener("click", () => {
          checkboxes.forEach((checkbox) => {
            const row = rowFor(checkbox);
            if (!row || row.hidden) return;
            checkbox.checked = checked;
            checkbox.dispatchEvent(new Event("change", { bubbles: true }));
          });
          updateCount();
        });
        return button;
      };

      const updateCount = () => {
        count.textContent = `${checkboxes.filter((checkbox) => checkbox.checked).length} из ${checkboxes.length} выбрано`;
      };

      actions.append(makeButton("Выбрать всё", true), makeButton("Снять выбор", false), count);
      fieldset.appendChild(actions);
      checkboxes.forEach((checkbox) => checkbox.addEventListener("change", updateCount));
      updateCount();
      fieldset.dataset.rolePermissionGroup = heading;
    });

    search.addEventListener("input", () => {
      const query = search.value.trim().toLocaleLowerCase("ru");
      groups.forEach((fieldset) => {
        const heading = (fieldset.querySelector("legend, h2")?.textContent || "").toLocaleLowerCase("ru");
        const headingMatches = Boolean(query) && heading.includes(query);
        let visibleRows = 0;
        fieldset.querySelectorAll('input[type="checkbox"][name^="cap__"], input[type="checkbox"][name^="act__"]').forEach((checkbox) => {
          const row = rowFor(checkbox);
          const matches = !query || headingMatches || (row || checkbox).textContent.toLocaleLowerCase("ru").includes(query);
          if (row) row.hidden = !matches;
          if (matches) visibleRows += 1;
        });
        fieldset.hidden = Boolean(query) && visibleRows === 0;
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initializeRolePermissionEditor);
  } else {
    initializeRolePermissionEditor();
  }
})();
