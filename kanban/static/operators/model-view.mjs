// A model describes the execution graph. Timing and run labels always come from the selected platform's records.
function measuredCases(operation, platform, lookup) {
  return (operation.cases?.[platform] ?? []).flatMap(caseId => {
    const item = lookup(operation.operator, caseId);
    return item ? [{operator: operation.operator, caseId, ...item}] : [];
  });
}

function sameCase(a, b) {
  return !!a && !!b && a.operator === b.operator && a.caseId === b.caseId;
}

export function selectModelStep(model, platform, lookup, stepId, selection) {
  const steps = (model?.stages ?? []).flatMap(stage => stage.steps);
  const hasData = (step, primaryOnly) => step.operators.some(op =>
    (!primaryOnly || op.kind === 'primary') && measuredCases(op, platform, lookup).length > 0);
  const step = steps.find(item => item.id === stepId) ?? steps.find(item => hasData(item, true)) ??
    steps.find(item => hasData(item, false)) ?? steps[0];
  const choices = (step?.operators ?? []).flatMap(op => measuredCases(op, platform, lookup));
  const best = choices.find(choice => sameCase(choice, selection)) ?? choices[0];
  return {stepId: step?.id ?? null, selection: best ? {operator: best.operator, caseId: best.caseId} : null};
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function choiceButton(className, key, selected, controls, onClick) {
  const button = element('button', className);
  button.type = 'button';
  button.dataset.modelFocus = key;
  button.setAttribute('aria-pressed', String(selected));
  button.setAttribute('aria-controls', controls);
  button.addEventListener('click', onClick);
  return button;
}

function stageNavigation(model, context, activeStage) {
  const nav = element('nav', model.stageFlow === 'sequential' ? 'mv-stages mv-sequence' : 'mv-stages');
  nav.setAttribute('aria-label', '模型阶段');
  for (const stage of model.stages) {
    const button = choiceButton('mv-stage', 'stage/' + stage.id, stage === activeStage, 'model-stage-steps', () => {
      if (stage !== activeStage) {
        const next = selectModelStep({stages: [stage]}, context.platform, context.lookup);
        context.onStep(next.stepId);
      }
    });
    button.append(element('strong', '', stage.name));
    if (stage.repeat) button.append(element('small', '', stage.repeat));
    const count = stage.steps.filter(step => step.operators.some(op =>
      measuredCases(op, context.platform, context.lookup).length > 0)).length;
    button.append(element('small', 'mv-stage-count', count + '/' + stage.steps.length + ' 步有实测'));
    nav.append(button);
  }
  return nav;
}

function stepNavigation(stage, context, activeStep) {
  const rail = element('nav', 'mv-steps');
  rail.id = 'model-stage-steps';
  rail.setAttribute('aria-label', stage.name + '的执行步骤');
  const list = element('ol', 'mv-step-list');
  for (const step of stage.steps) {
    const row = element('li');
    const button = choiceButton('mv-step', 'step/' + step.id, step === activeStep, 'model-step-detail',
      () => context.onStep(step.id));
    button.append(element('span', 'mv-step-node'), element('span', 'mv-step-name', step.name));
    const count = step.operators.reduce((sum, op) => sum + measuredCases(op, context.platform, context.lookup).length, 0);
    if (count) {
      const badge = element('span', 'mv-step-count', count);
      badge.title = count + ' 项实测规格';
      badge.setAttribute('aria-label', badge.title);
      button.append(badge);
    }
    row.append(button);
    list.append(row);
  }
  rail.append(list);
  return rail;
}

const micros = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 2});

function caseButton(item, selected, onCase) {
  const label = item.label || item.caseId;
  const [title, ...values] = label.split(' · ');
  const description = values.join(' · ') || item.dimensions;
  const key = JSON.stringify([item.operator, item.caseId]);
  const button = choiceButton('mv-case', 'case/' + key, sameCase(selected, item), 'trend',
    () => onCase({operator: item.operator, caseId: item.caseId}));
  const spec = element('span', 'mv-case-spec');
  spec.append(element('span', 'mv-case-name', title));
  if (description && description !== title) spec.append(element('small', 'mv-case-shape', description));
  if (item.dimensions) spec.title = item.dimensions;
  const time = element('span', 'mv-time');
  if (Number.isFinite(item.us)) {
    time.append(element('strong', '', micros.format(item.us)), element('small', '', 'µs'));
  } else {
    time.append(element('small', '', '无 NPU 记录'));
  }
  button.title = '查看' + item.operator + ' · ' + label + '的耗时趋势';
  button.append(spec, time, element('span', 'mv-chevron'));
  return button;
}

function stepDetail(step, stage, context, selected, recent) {
  const panel = element('section', 'mv-detail');
  panel.id = 'model-step-detail';
  panel.setAttribute('aria-labelledby', 'model-step-name');
  const title = element('h3', '', step.name);
  title.id = 'model-step-name';
  const heading = element('div', 'mv-detail-heading');
  heading.append(element('span', 'mv-context', stage.name), title);
  if (step.shape) heading.append(element('p', 'mv-shape', step.shape));
  panel.append(heading);
  const visible = step.operators.filter(op => op.kind !== 'benchmark' || op.cases?.[context.platform]?.length);
  if (!visible.length) {
    panel.append(element('p', 'mv-empty', '暂无独立算子映射'));
    return panel;
  }

  const label = element('div', 'mv-column-titles');
  label.append(element('span', '', '算子 / 规格'), element('span', '', 'NPU 耗时'));
  panel.append(label);
  const comparisons = element('section', 'mv-comparisons');
  comparisons.setAttribute('aria-label', '同形对照');
  for (const op of visible) {
    const block = element('div', 'mv-op');
    const name = element('div', 'mv-op-heading');
    const cases = measuredCases(op, context.platform, context.lookup);
    if (cases.length) {
      const last = recent.get(context.platform + '/' + op.operator);
      const target = cases.find(item => item.caseId === last) ?? cases[0];
      const jump = choiceButton('mv-op-link', 'op/' + op.operator, selected?.operator === op.operator, 'trend',
        () => context.onCase({operator: op.operator, caseId: target.caseId}));
      jump.textContent = op.operator;
      jump.title = '查看' + op.operator + '的耗时趋势';
      name.append(jump);
    } else {
      name.append(element('strong', '', op.operator));
    }
    if (op.role) name.append(element('span', 'mv-role', op.role));
    if (op.kind === 'candidate') name.append(element('span', 'mv-kind', '候选映射'));
    block.append(name);
    if (cases.length) {
      for (const item of cases) block.append(caseButton(item, selected, context.onCase));
    } else {
      block.append(element('p', 'mv-no-data', context.missingPackage ?? '该平台暂无实测'));
    }
    if (op.kind === 'benchmark') {
      if (!comparisons.childElementCount) comparisons.append(element('h4', '', '同形对照'));
      comparisons.append(block);
    } else {
      panel.append(block);
    }
  }
  if (comparisons.childElementCount) panel.append(comparisons);
  return panel;
}

const recentByContainer = new WeakMap();

export function renderModelView(container, context) {
  const {model, platform, lookup} = context;
  const {stepId, selection} = selectModelStep(model, platform, lookup, context.stepId, context.selection);
  const stage = model?.stages.find(item => item.steps.some(step => step.id === stepId));
  if (!stage) {
    container.replaceChildren(element('p', 'mv-empty', '暂无模型结构'));
    return;
  }
  const step = stage.steps.find(item => item.id === stepId);
  if (!recentByContainer.has(container)) recentByContainer.set(container, new Map());
  const recent = recentByContainer.get(container);
  if (selection) recent.set(platform + '/' + selection.operator, selection.caseId);
  const active = container.contains(document.activeElement) ? document.activeElement.dataset.modelFocus : null;
  const view = element('div', 'mv-view');
  const layout = element('div', 'mv-layout');
  layout.append(stepNavigation(stage, context, step), stepDetail(step, stage, context, selection, recent));
  view.append(stageNavigation(model, context, stage), layout);
  container.replaceChildren(view);
  if (active) {
    [...view.querySelectorAll('[data-model-focus]')].find(button => button.dataset.modelFocus === active)
      ?.focus({preventScroll: true});
  }
}
