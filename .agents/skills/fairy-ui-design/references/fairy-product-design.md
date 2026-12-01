# Fairy Requirements and UI Design

## Choose the scope

- **Requirements or PRD review:** use [requirements and flows](requirements-and-flows.md).
  Reconcile the current brief, relevant prior decisions, and available evidence.
  Preserve existing requirement IDs and turn uncertain claims into checkable questions.
- **Page design or prototype:** use [page design and prototype handoff](prototype-handoff.md).
  Carry the relevant requirements into screen, control, state, and acceptance specs.
  Choose fidelity and tools according to the review question.
- **UI implementation or audit:** use [design standards](design-standards.md)
  and the applicable [interaction patterns](interaction-patterns.md).
  For a web dashboard redesign, follow the workbench decisions below and the
  [page-by-page task map](web-workbench.md).
  Check the actual controls from their normal entry points. A focused visual change
  can start with the existing requirements and affected states.

For an end-to-end request, connect the problem and flow to the page spec, prototype,
and acceptance evidence. Read [sources and rationale](sources-and-rationale.md)
when attribution or a design reference matters.

## Direction

- Product: a local-first personal cognition workspace where the owner reviews
  memory, teaches knowledge, grants scoped abilities, and supervises autonomy.
- Character: quiet, exact, alive.
- World: a macOS observatory and instrument panel, with provenance and state
  rails rather than decorative AI imagery.
- Moments: source provenance and the current state of cognition or execution.
- Signature: a restrained trace rail that connects a visible action or answer
  to its state, evidence, permission, and recoverability.

## 网页后台的设计决策

从小齐 UI 设计师的工作台参考中沿用三种做法：让关键对象与后续动作相邻，用柔和材质区分操作层级，用真实指标解释队列及状态。具体取舍由页面任务决定。

- **先定首屏任务。** 运行页先回答「现在发生什么」并给出入口；审阅页同时呈现候选对象和证据；配置页把授权范围、改动与保存回执放在一起。开工前为每页写出「选择什么 → 执行什么 → 在哪里看到结果」。
- **图表与列表共用口径。** 数字注明单位或对象，区分空值、零和读取失败。图例若能筛选列表，必须共用状态值，能够用键盘选择和清除。只有具有时间戳的观测序列才绘制趋势。
- **材质服务于层次。** 导航、选中对象和状态摘要可用局部蓝白渐变及轻阴影。正文、原文、长表单用安静的底色。警告、失败和未授权要有文本；焦点环与选中态分别可见。
- **逐页兑现。** 改动主操作的位置、信息分组或详情展开方式后，用真实入口验证。宽屏并列工作对象和依据，窄屏按任务顺序堆叠。查看截图之外，还要切换记录、编辑草稿、返回上一步并核对数据。

## Required decisions

1. Explain a function through at least one visible mechanism: spatial grouping,
   direct control, selected state, live result, before/after transition, or
   recoverable history. Use prose only for safety, privacy, irreversible effects,
   unavailable capabilities, and error recovery.
2. Keep the macOS sidebar legible before removing capability: fixed identity
   area, grouped and scrollable middle navigation, and fixed low-frequency
   tools. Show one unambiguous current location.
3. Choose the smallest surface that can hold the task. Use the popup selection
   matrix in the standards instead of calling every overlay a “弹窗”.
4. Match the wait state to the missing information. Use geometry-shaped
   skeletons when layout is known, determinate progress for measurable work,
   and aspect-ratio-reserved blur-up media for images. Use a spinner only for a
   short wait with unknown structure.
5. Use contained disclosure only when the collapsed control still communicates
   the hidden object, count, progress, or next action. Expanded state must be
   reversible and must not depend on hover or gesture alone.
6. Use continuous-curvature corners on Apple-native rounded rectangles and as a
   progressive enhancement on web. Preserve ordinary `border-radius` and
   concentric nesting as the fallback.
7. Do not let a backdrop click dismiss a form with unsaved input. Confirmation
   dialogs never dismiss on backdrop click.
8. Use action-specific labels such as “删除来源” or “遗忘这条记忆”. Do not use
   generic “是/否” confirmation labels.
9. Use one border layer. Prefer separators and surface changes for nested rows.
   When a child surface is visibly nested, set its radius with
   `inner_radius = outer_radius - gap`.
10. Motion must answer an action or show system state. Name an effect before
   implementing it. Prefer opacity, transform,
   color and small number changes. Never animate layout dimensions, large blur,
   or looping decoration. Respect reduced motion.
11. Identify the surface before making navigation decisions. The Fairy web
    admin uses a desktop sidebar and a page menu in the header at narrow
    widths. Native iPhone can use a tab bar, sheets, safe areas, and 44pt
    targets. A narrow PWA viewport retains the web admin role.

## Workflow

1. Inventory the affected pages, sidebar groups, overlays, waits, and disclosure
   controls. Identify the primary task on each.
2. Audit explanatory paragraphs and replace those that describe an available
   action, state, hierarchy or transition with functional UI.
3. Specify component type, collapsed/loading/error/populated states, copy,
   keyboard/focus behavior, mobile adaptation, motion vocabulary and
   accessibility before editing.
4. Implement with existing product tokens and components before adding new ones.
5. Render desktop, iPhone, dark, reduced-motion, fast/slow loading, empty,
   error, collapsed, expanded and populated states. Verify no overflow, unnamed
   controls, inconsistent targets, clipped content, baked-in placeholders,
   unexpected layout shift or browser errors.
6. Test state-preserving behavior: IME composition, dirty forms, scroll
   following, long filenames, split-pane resizing, fixed/scrollable sidebar
   regions, disclosure focus return, drawer close behavior and
   notification/update arrival.

Do not copy video frames, component-library layouts or proprietary assets.
Translate their observable principles into Fairy-specific behavior.
