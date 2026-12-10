import {countLabel, families, familyOf, filterOperators} from './directory.mjs';

function span(className, text) {
  const element = document.createElement('span');
  element.className = className;
  element.textContent = text;
  return element;
}

export function createOperatorPicker($) {
  const native = $('operator');
  const trigger = $('operator-trigger');
  const dialog = $('operator-picker');
  const search = $('operator-search');
  const sort = $('operator-sort');
  const measured = $('operator-only-measured');
  const list = $('operator-options');
  const reset = $('operator-reset');
  if (typeof dialog.showModal !== 'function') return {update() {}};

  let catalog = {};
  let populatedFamilies = new Set();
  let measuredCounts = {};
  let platformLabel, family = '', active;
  const familyButtons = new Map();
  for (const label of ['', ...families]) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'op-family';
    button.append(span('', label || '全部'), document.createElement('small'));
    button.onclick = () => {
      family = label;
      render();
    };
    $('operator-families').append(button);
    familyButtons.set(label, button);
  }

  function highlight(row, scroll = false) {
    list.querySelector('[data-active="true"]')?.removeAttribute('data-active');
    active = row?.dataset.name;
    for (const control of [search, list]) {
      if (row) control.setAttribute('aria-activedescendant', row.id);
      else control.removeAttribute('aria-activedescendant');
    }
    if (row) {
      row.dataset.active = 'true';
      if (scroll) row.scrollIntoView({block: 'nearest'});
    }
  }

  function render(prefer) {
    const matching = filterOperators(catalog, {query: search.value, counts: measuredCounts, onlyMeasured: measured.checked, sort: sort.value});
    const counts = new Map();
    for (const name of matching) {
      const label = familyOf(name);
      counts.set(label, (counts.get(label) ?? 0) + 1);
    }
    for (const [label, button] of familyButtons) {
      button.hidden = Boolean(label) && !populatedFamilies.has(label);
      button.setAttribute('aria-pressed', String(label === family));
      button.lastChild.textContent = label ? counts.get(label) ?? 0 : matching.length;
    }
    const names = family ? matching.filter(name => familyOf(name) === family) : matching;
    const rows = names.map((name, index) => {
      const row = document.createElement('div');
      row.className = 'op-option';
      row.dataset.name = name;
      row.id = 'operator-option-' + index;
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', String(native.value === name));
      const check = span('op-check', '✓');
      check.setAttribute('aria-hidden', 'true');
      const meta = span('op-option-meta', countLabel(measuredCounts[name]));
      row.append(span('op-option-name', name), meta, check);
      return row;
    });
    list.replaceChildren(...rows);
    list.hidden = rows.length === 0;
    $('operator-empty').hidden = rows.length !== 0;
    $('operator-count').textContent = platformLabel + ' · ' + names.length + ' 个算子';
    reset.hidden = !(search.value || family || measured.checked);
    if (!prefer) list.scrollTop = 0;
    highlight(rows.find(row => row.dataset.name === prefer) ?? rows[0], Boolean(prefer));
  }

  function choose(name) {
    if (!name) return;
    dialog.close();
    if (native.value === name) return;
    native.value = name;
    native.dispatchEvent(new Event('change', {bubbles: true}));
  }

  trigger.onclick = () => {
    search.value = '';
    family = '';
    render();
    dialog.showModal();
    trigger.setAttribute('aria-expanded', 'true');
    search.focus();
  };
  dialog.addEventListener('close', () => {
    trigger.setAttribute('aria-expanded', 'false');
    trigger.focus({preventScroll: true});
  });
  $('operator-close').onclick = () => dialog.close();
  dialog.onclick = event => {
    if (event.target === dialog) dialog.close();
  };
  list.onclick = event => choose(event.target.closest('[role="option"]')?.dataset.name);
  search.oninput = () => render();
  measured.onchange = sort.onchange = () => render();
  reset.onclick = () => {
    search.value = '';
    family = '';
    measured.checked = false;
    render();
    search.focus();
  };
  dialog.onkeydown = event => {
    if (event.isComposing || (event.target !== search && event.target !== list)) return;
    const row = list.querySelector('[data-active="true"]');
    let next;
    switch (event.key) {
      case 'ArrowDown': next = row?.nextElementSibling ?? row; break;
      case 'ArrowUp': next = row?.previousElementSibling ?? row; break;
      case 'Home':
      case 'End':
        if (event.target === search) return;
        next = event.key === 'Home' ? list.firstElementChild : list.lastElementChild;
        break;
      case 'Enter':
        event.preventDefault();
        choose(active);
        return;
      default: return;
    }
    event.preventDefault();
    highlight(next, true);
  };
  $('operator-native-label').hidden = true;
  $('operator-custom').hidden = false;
  return {
    update(operators, counts, label) {
      catalog = operators;
      populatedFamilies = new Set(Object.keys(operators).map(familyOf));
      measuredCounts = counts;
      platformLabel = label;
      trigger.disabled = native.disabled;
      $('operator-current').textContent = native.value || '选择算子';
      if (dialog.open) render(active);
    }
  };
}
