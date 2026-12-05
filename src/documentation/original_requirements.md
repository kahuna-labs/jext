# Original Requirements:

``````````
# Jext — Actual Product Requirements

**Product:** A visual software delivery workspace.
**Scope:** The implemented demonstration, reviewed on 14 November 2026.
**Technology:** React, TypeScript and MUI; FastAPI, SQLAlchemy and SQLite.
**Status:** Requirements aligned with the current source implementation, including the latest local changes. A deployed installation must receive and publish those changes before exhibiting the same behavior.

## 1. Purpose and scope

Jext brings product definition, project delivery, Sprint planning, execution, people allocation and reporting into one workspace. People work on persistent delivery objects rather than maintaining separate copies of the same work for each screen.

The application shall support connected journeys for Product owners, Delivery managers, Contributors and administrators. A person shall be able to move from an authorized work item to its planning, execution and reporting context while retaining that item's identity.

The demonstration shall operate deterministically through ordinary UI controls and server operations. AI is not required for authentication, authorization, planning, execution, reporting or administration.

This document specifies the current demonstration. Source files, database tables, older interface contracts or protected route stubs alone do not establish a complete user-facing capability. Features explicitly identified as unavailable below are outside this implemented product baseline.

## 2. Workspace and navigation

### 2.1 Main surfaces

| Surface | Implemented purpose |
| --- | --- |
| For You | Assigned Tasks, delivery messages and compact Sprint summaries relevant to the signed-in user. |
| Product Backlog | Product-level organization of Initiatives, Epics and Stories, with access to related Tasks and personas. |
| Plan | A calendar of Sprints and proposed Stories, with project-local selection and lifecycle actions. |
| Outline | Delivery scope for a selected project and Sprint, including admitted Stories, child Tasks and available proposed work. |
| Board | Workflow execution of Tasks in a selected Sprint. |
| People | Authorized team capacity, member workloads and project/work allocations for a selected period. |
| Timeline | A read-only calendar of authorized project Sprints, their dates, lifecycle states and delivery summaries. |
| Pulse | Delivery metrics, contributing work, Sprint comparison and recorded historical reporting. |
| Administration | Accounts, products, projects, teams, roles and policies, audit history. |
| Account | The signed-in user's username, password and session operations. |

### 2.2 Navigation groups and discovery

The side menu shall group Product Backlog, Plan and Administration under Workspace. Projects and the delivery perspectives shall belong to Delivery. Account, workspace selection and logout shall remain available through Manage.

A group heading shall be omitted when it has no visible entries. The former Personal View Settings box and its Search, Commands and Archive entries are not part of the current side menu.

Perspective discovery shall follow server-produced access decisions. Changing or injecting a menu entry in the browser shall not authorize its API operations.

Project choices shall contain accessible projects. Delivery Sprint choices shall show started Sprints in temporal order, with the current Sprint first and older Sprints available after it. Future Sprints belong in planning rather than the delivery Sprint selector. Outline shall expose Sprint selection even when no Sprint has yet been chosen.

Global search shall be available from workspace navigation and a keyboard shortcut. It shall open a focused overlay without replacing the current perspective. Search shall discover authorized Products, Initiatives, Epics, Stories, Tasks, Projects, Sprints and users where directory access permits, with results grouped by object type. Arrow keys shall navigate results and Enter shall open the selected object in its permitted context and shared popup where applicable. Results and previews shall obey existing access and disclosure decisions. Global search is not a command-execution palette.

### 2.3 Context and local choices

The browser shall retain workspace, project, team, Sprint or interval, perspective, filters, selection and inspection context where the destination supports them. Switching views shall not create new work-item identities or modify shared work merely to preserve presentation.

Plan shall have its own project selector, including an explicit All Projects choice. Its calendar and available work shall respond to that local choice. Administration shall use its own project-management context; it shall not depend on the global delivery project's selection.

Personal navigation and Board arrangement preferences shall be distinct from shared delivery data. A personal arrangement shall not change work-item hierarchy, shared rank, Sprint membership or authorization.

The responsive workspace shall provide a usable navigation drawer and content area, resize controls where implemented, visible focus and reduced-motion styling. This baseline does not require a detachable bottom tray or a general dockable-window system.

## 3. Product, project and work model

### 3.1 Products and projects

A workspace shall contain multiple products. Each project shall belong to exactly one product, and a product may have multiple recipient projects.

Workspace administration shall support creating, updating and archiving products, selecting their Product owners, creating projects and maintaining project-to-product associations. Product owner candidates shall have the Product owner business role; selecting an arbitrary account shall not make it eligible by label alone.

The Product Backlog shall organize product intent across its recipient projects. Project delivery shall use the work assigned or handed off to that project without destroying the product hierarchy.

Each Project shall have exactly one associated Team; one Team may participate in multiple Projects, including those of different Products. Only the Workspace administrator shall establish or change Product–Project and Team–Project associations and the percentage of Team time allocated to each Project. A Delivery manager may manage execution in several Projects and Teams without acquiring workspace-management authority.

### 3.2 Hierarchy

The supported product hierarchy is:

`Product → Initiative → Epic → Story → Task`

Initiatives belong directly to Products. The explicit Initiative, Epic, Story and Task parent links retain product planning hierarchy independently of project and Sprint delivery relationships. The product parent and delivery context shall be handled consistently by the relevant operation.

A Task shall belong directly to a Story. Nested Tasks and a separate Subtask delivery type are not supported. Bug and Feature are not separate user-facing work types in this baseline.

Hierarchy operations shall reject invalid parent types and cycles. A Task shall not become an independent Sprint planning unit by being detached from its Story. Moving work between projects shall validate the destination product/project relationship and the required authority.

### 3.3 Identity and revision

Objects shall have stable text identifiers. Generated identifiers may contain UUID-derived values, but API consumers shall treat them as opaque strings. Human-readable project keys identify work in the UI and do not replace the canonical identifier.

Editing, ranking, changing a horizon, admitting a Story to a Sprint or transitioning a Task shall retain object identity. Comments and recorded activity shall continue to refer to that identity.

Mutable resources shall carry revisions. An operation based on an outdated revision shall be rejected or reconciled through its supported workflow rather than silently overwriting a concurrent update.

### 3.4 Estimates and completion

Task story points shall be the authoritative delivery estimates. Story, Epic and higher-level totals shall be derived from their Tasks and shall not be added again to commitment or velocity.

A Story may have a provisional estimate for early planning. A provisional estimate shall remain distinguishable from the Task estimates used for delivery accounting.

A Task shall have two execution dimensions: `workflow_status` (`backlog`, `in_progress`, `review` or `done`) and `completion_percentage` (0–100). They shall be independently editable by authorized users except for the mandatory Done/100% equivalence: setting the workflow to `done` shall set percentage to 100; setting percentage to 100 shall set workflow to `done`; and reopening or moving out of `done` shall require a percentage below 100. All other state/percentage combinations are permitted subject to the current execution authorization and workflow-transition rules. A completed Task shall therefore be represented by both `done` and 100%, while a Task in Review may have any percentage below 100. A distinct completion action shall follow these same rules.

A Story's manual product completion and product horizon shall not be mistaken for independent Task execution evidence. Reporting shall use recorded delivery events and membership rather than infer past completion from the current Story card alone.

### 3.5 Ordering and horizons

Product organization shall use the horizons Now, Next, Later and Done. Epic and Story cards shall retain the shared horizon color coding across the Product Backlog, planning and delivery references.

Initiatives, Epics and Stories may have a meaningful canonical order. Tasks have no shared priority rank to be changed by rearranging Board cards. Board display and collapse preferences shall remain personal; a drop within the same workflow column shall not establish a new shared order.

### 3.6 Direct-manipulation contract

Every supported drag shall have a defined source object, valid destination and domain outcome. A visible object may be inspectable while remaining non-draggable. Drag availability shall use the applicable server-derived action projection, ownership and current resource state rather than the fact that the user can open its popup.

Pointer dragging shall have an activation threshold so an ordinary click can still inspect the object. Embedded buttons, menus and form controls shall retain their own interactions rather than accidentally initiate a drag. The supported keyboard drag path shall provide lift, movement, drop and cancellation instructions.

During a Product Backlog or Plan drag, a compact preview shall identify the dragged work and the source shall remain recognizable. Eligible hovered destinations shall show their current target treatment. A positional insertion target and a containing cell shall have different meanings; dropping into a cell shall not be interpreted as an arbitrary coordinate on a free-form canvas.

Escape or the supported drag-cancel action shall abandon an uncommitted gesture and clear its temporary preview. Dropping outside an accepted destination shall not persist a move. Once a drop has submitted a mutation, cancellation shall not be presented as an undo of a server operation already in progress.

A drop may update the local presentation provisionally where optimistic behavior is implemented. The UI shall distinguish that provisional result from authoritative settlement. The server shall validate current access, type/parent/destination rules, revisions and the operation's domain constraints before confirming the result.

On denial, conflict or an uncertain outcome, the surface shall use its supported reconciliation or stale-view recovery. It shall not leave a provisional move looking like an independently confirmed change. A universal animated rollback, unrestricted Undo or cross-surface multi-object drag is not established merely by this interaction contract.

| Surface/gesture | Meaning of the supported operation |
| --- | --- |
| Product Prioritization: Epic to a destination cell or insertion position | Change the Epic's Initiative/horizon and permitted sibling order. |
| Storyboard: Story to a destination cell or insertion position | Change the Story's Epic/horizon and permitted sibling order, subject to delivery/project constraints. |
| Plan: available Story to a suitable Sprint or its Proposed Backlog | Create or move the supported Sprint proposal; do not silently admit the Story or start execution. |
| Plan: drag a permitted calendar date handle | Change the corresponding Sprint date boundary through the Sprint edit operation and its permission. |
| Board: eligible Task to a permitted workflow destination | Change Task workflow state. A drop within the source column shall not create a shared Task rank or persist a new order. |
| Timeline: select a Sprint bar | Inspect that Sprint and establish its delivery context. The current Timeline has no date-dragging, resizing or work-item scheduling operation. |
| Pulse: chart brush or range slider | Change the local visible chart range; do not move delivery work or automatically fetch a wider historical period. |

People allocation editing and Task handoff shall use their implemented forms and controls. The requirements shall not infer cross-person assignment dragging, arbitrary allocation-bar manipulation or a permission-granting gesture from a visual lane alone.


## 4. Product Backlog

### 4.1 Product access and presentation

The surface shall offer products the user is authorized to inspect. Assigned Product owners shall gain Product Backlog access through the product ownership relationship and the applicable server posture.

Once product-level backlog authority is established, descendants shall be read through that product boundary. Repeated discovery of independent item audiences is not part of the product backlog model. Product ownership shall not automatically grant access to unrelated products or substitute for project participation in delivery views.

The backlog shall display product structure, horizon groups, expandable descendants and connected project choices. Branches shall support bounded child loading rather than requiring the entire product tree to be rendered at once.

#### 4.1.1 Product Backlog layout and visual organization

The Product Backlog shall retain the common workspace navigation at the left and a light main content region headed by a breadcrumb. Its local Product selector shall appear near the top of the content region. Deeper product views shall show the selected product name prominently, followed by the relevant view title. The content shall favor compact cards, narrow separators and contained scrolling over large free-form panels.

**Product Overview.** Beneath the Product selector and product heading, the product goal and summary shall appear as clearly labeled text rows. A separate Personas panel shall follow, with a short explanation and an Open Personas action aligned to its right. The Initiatives section shall appear below as a bordered list: its header shall show the section name, available count and Open Product Prioritization action; each Initiative row shall have a narrow colored accent at its left edge, a title and short description, and an Open Storyboard action at its right. Initiative rows shall be vertically stacked and readable without opening a separate inspection panel.

**Product Prioritization.** The main area shall be a grid with a narrow Initiatives rail on the left and broad priority columns labeled Now, Next and Later, in that order. Each Initiative occupies one horizontal lane across all priority columns. Its name shall appear in the narrow rail, arranged vertically where needed to preserve horizontal space, together with the applicable up/down ordering arrows and action-menu control. Each Initiative/horizon cell shall contain small rectangular Epic cards positioned from the upper-left, with available + Epic creation at the upper-right; empty cell space shall remain visible. Epic cards shall show a small work key above a short, wrapping title. Thin borders shall separate lanes and columns. The header and cards shall use coordinated horizon colors: cool pale lavender for Now, warm pale beige for Next, and neutral pale gray for Later. When Done is shown, it shall extend the same grid rather than form another view.

**Storyboard.** A compact toolbar beneath the product heading shall present the Initiative selector, Find stories input and Persona filter, with the available view menu. Below it, the selected Initiative's Epics shall form adjacent vertical columns in a horizontally scrollable matrix. Each Epic column shall have a compact header containing its work key, title and action control. Under that header, the column shall be divided into clearly separated Now, Next and Later Story rows. Each row shall show its horizon label and contextual + Story action above a dense arrangement of small rectangular Story cards, with bounded internal scrolling when a row contains more cards than can fit. Story cards shall show their work key, a short wrapping or truncated title, and any applicable Proposed, In Sprint or completion indicators. The Story's row color shall follow its own horizon, independently of the Epic header's color. The outer matrix shall retain horizontal scrolling across additional Epics without losing the row structure.

The layouts specify positioning, hierarchy, relative density, card treatment and color use. Product names, item counts, work keys and example text are variable data, not fixed UI content. Action availability, menus, popup behavior, drag outcomes and authorization shall follow the applicable functional requirements rather than be inferred from a card's appearance.


#### 4.1.2 Product Overview

Product Overview shall keep the selected product, its goal and summary prominent. Personas shall have their own entry, followed by the Initiative list and its available navigation actions. Open Storyboard shall establish the chosen Initiative context; Open Product Prioritization shall display the product's prioritization grid.

The product title and workspace breadcrumb shall retain orientation when entering a deeper product view. Returning to Product Overview shall retain the selected product rather than silently selecting an unrelated product or delivery project.

#### 4.1.3 Product Prioritization

The primary prioritization command shall be the up/down arrows on the side of the Initiative lanes. They shall let the owner order the Initiative groups and thereby arrange the Epic-bearing lanes in the desired priority sequence. These controls shall be described and made discoverable before the secondary drag-and-drop and Move / reprioritize interactions.

The arrows operate on the containing Initiative lane: a move shall carry that lane's displayed Epic cells with it while retaining each Epic's identity, parent, horizon and own sibling order. The current implementation shall not be described as arrows on an individual Epic card or as an arrow operation that changes a single Epic's Now/Next/Later classification.

The grid shall also express two independent dimensions: the owning Initiative and the Epic's priority horizon. Moving an individual Epic to another cell shall have a defined parent/horizon result. Reordering Initiative lanes shall not imply a change to Task workflow or Sprint admission.

Epic cards shall retain their key, readable title and horizon styling. The contextual Add Epic action shall establish the corresponding Initiative and horizon for creation. Initiative ordering controls and action menus shall remain subject to their current permissions.

Done shall remain a supported horizon exposed through the implemented Show Done/Hide Done controls. Its optional display shall extend the same grid model rather than introduce a separate product dataset.

#### 4.1.4 Storyboard

Storyboard shall retain the selected product and Initiative, provide Story search and Persona filtering, and arrange the Initiative's Epics horizontally. Each Epic header shall identify that Epic; each Story card shall retain its own key, title, horizon and available delivery/completion signals.

The Epic header's horizon and the Story's row shall have independent meanings. An Epic's Done styling shall not, by itself, move all its Stories into Done or mark all their Tasks complete. Story priority, manual completion, proposal and Sprint admission shall remain separate state dimensions.

In Sprint and Proposed badges shall communicate the corresponding delivery relationship. Completion indicators shall retain their supported meaning and shall not be substituted for those badges. Colors shall remain coherent with the same objects in Plan and Outline.

Story cells shall use compact cards, contextual Add Story controls and bounded internal scrolling. The workspace shall permit horizontal navigation across Epic columns while keeping the row structure recognizable. The supported Load more Stories action shall make paginated content reachable; a visible subset shall not be described as the entire branch.

### 4.2 Editing and organization

Authorized owners shall be able to create and edit supported product objects, organize them under valid parents, reorder eligible siblings and move Epics or Stories between horizon groups.

The common popup editor shall expose fields relevant to the object: product intent and notes for higher levels; business value and horizon for Epics; title, persona, narrative, acceptance criteria and provisional planning information for Stories; content and completion criteria for Tasks.

The supported split operation shall create valid resulting Stories or Tasks while preserving required context and checking current revisions. It is not the creation of a legacy Subtask hierarchy.

Drag destinations and menu alternatives shall identify valid outcomes. A successful move shall preserve identity and return the authoritative changed objects. A rejected or uncertain move shall not be presented as confirmed success.

Selecting an Initiative, Epic, Story or Task for inspection/editing shall open that object's shared popup described in §7. The object shall not acquire a different field definition or different editing authority merely because it was opened from a prioritization cell, Storyboard card, delivery row or report reference.

The implemented menus shall expose the applicable inspection, creation, movement/reprioritization, splitting, delivery-handoff, proposal-removal and deletion actions only where their resource and permission conditions are satisfied. Navigation actions, such as opening a Sprint Outline, shall preserve their corresponding project/Sprint context. The presence of a card, action icon or layout region shall not imply an action absent from the specified menus and permissions.

#### 4.2.1 Product drag sources and destinations

Drag-and-drop shall complement the primary side-arrow prioritization command in §4.1.3. It shall provide the supported individual/group parent, horizon and insertion changes rather than replace lane ordering as the main prioritization interaction.

An eligible Epic card in Product Prioritization and an eligible Story card in Storyboard shall be draggable. Their current `canMove` projection, product-management posture and pending/stale state shall determine whether dragging is available.

| Gesture | Required result |
| --- | --- |
| Epic within the same Initiative and horizon | Reorder among its siblings when dropped on a valid insertion position. |
| Epic to a different horizon in the same Initiative | Retain its parent and change its priority horizon, placing it at the chosen destination position. |
| Epic to another eligible Initiative cell | Change its valid Initiative parent and destination horizon, subject to product/project and recorded-work constraints. |
| Story within the same Epic and horizon | Reorder among its siblings when dropped on a valid insertion position. |
| Story to another horizon in the same Epic | Retain its Epic parent and change its own horizon. |
| Story to another eligible Epic column/cell | Change the permitted Epic parent and destination horizon; validate any resulting project relationship or transfer. |
| Card/group to the body of a destination cell | Append to that destination's supported sibling group. |
| Card/group to the insertion target before another card | Insert before that card while retaining the moved group's supported relative order. |

An Epic shall not be accepted as a Story-cell child or a Story as an Epic-cell child. The operation shall not change work type, create a nested Task hierarchy or treat priority movement as Sprint admission.

Initiative ordering shall use its implemented up/down and action controls. This baseline shall not imply that the Initiative rail itself supports the same card drag operation merely because it contains a menu icon.

#### 4.2.2 Selection, feedback and completion

A normal card click shall open the shared popup. Modifier-assisted selection shall support the implemented additive selection behavior. Dragging a selected card may move the eligible, visible, same-type selected group. The drag preview shall identify the leading object and show the moved count for a group; a mixed selection shall not be presented as a single heterogeneous hierarchy operation.

During dragging, the source cards shall remain visible with the implemented subdued treatment. A hovered acceptable cell shall show its containing outline, while an active before-card target shall show an insertion line. Ineligible type targets shall not appear equivalent to valid targets. The preview shall retain its compact card size rather than grow to the destination cell's dimensions.

On a valid drop, the product view shall show the provisional parent/horizon/order result and queue its supported persistence operation. A later queued move shall use confirmed revisions as the preceding operation settles. Background saving shall be visible through the current saving indicator; moving a card shall not require closing and reopening the whole product view.

The server operation shall receive the moved item identities, destination parent, horizon, insertion reference where applicable, and expected revisions. A confirmed same-project Story move shall retain the Story's identity, child Tasks and recorded Sprint relationships; it shall not recreate delivery work to achieve a visual move.

If the requested move conflicts with Sprint-assigned/recorded work or another domain boundary, the surface shall report the rejection and reconcile through the supported path. For an unconfirmed product save that leaves the view stale, further editing shall pause and Reload view shall recover authoritative data. The requirements shall not promise unconditional rollback or automatic retry for every failure category.

#### 4.2.3 Menus, keyboard operation and permissions

The Move / reprioritize menu dialog shall provide its supported parent and horizon choices and Move to bottom action. It shall use the same mutation rules as the corresponding drag destination. Product cards shall also provide the implemented keyboard lift/move/drop/cancel path; Enter shall remain available to inspect the object.

Changing a parent or horizon by dragging shall not bypass a field or action restriction that would apply through a form/menu. Destination permission shall be checked independently of source readability, and another product/project shall not become an eligible destination merely because its identifier is known.

The outcome shall retain the appropriate horizon styling and delivery badges. A priority drop shall not resolve a blocker, complete a Task, create an assignment or silently change an object's discussion audience.

### 4.3 Personas and delivery handoff

The product workspace shall support reusable personas that can be selected for Stories. Persona editing shall follow the server's Product owner control projection.

Sending eligible product work to Outline shall make it available as proposed delivery work for a recipient project. This action shall retain the product hierarchy and shall not itself admit the Story to a Sprint.

Product priority, project handoff, Sprint proposal, Sprint admission and Task workflow status shall be separate concepts.

### 4.4 Product Backlog menus and contextual actions

#### 4.4.1 Description and interaction standard

Each menu shall be described by its location/trigger, entries, visibility conditions, enabled conditions, immediate result and any later confirmation needed to persist a change. A menu action that only opens a dialog shall be distinguished from an action that submits a mutation immediately.

Opening or dismissing a menu shall not mutate product data. Selecting an entry shall close that menu and perform its stated navigation, popup or operation. Outside-click/Escape dismissal shall follow the supported menu behavior. Menu buttons and entries shall remain keyboard reachable and carry the implemented accessible names; the specification does not require a browser right-click menu where only an action button is implemented.

Reading an object, managing its containing product and performing a particular action shall remain different authorities. An entry may be omitted when inapplicable or unauthorized. A displayed action may still be rejected after a revision/permission change. A busy state shall disable the relevant commit controls; opening a menu shall never bypass pending-operation or stale-view safeguards.

The following inventories describe the current entries. Future changes to these menus shall retain this level of description rather than merely state that a contextual menu exists.

#### 4.4.2 Product Overview navigation and selectors

Product Overview uses direct navigation controls rather than a universal product action menu:

| Entry point | Options/action | Result and persistence |
| --- | --- | --- |
| Product selector above the view | Select an accessible product. | Load that product's overview and related product scope. Selection is navigation; it does not edit the product. |
| Open Personas | Open the product workspace's persona view. | Show the available persona records and permitted creation/editing controls. No persona is created merely by opening the view. |
| Open Product Prioritization in the Initiative-list header | Open the Initiative/Epic prioritization grid. | Retain the selected product. No ranking or horizon changes occur. |
| Open Storyboard on an Initiative row | Open that Initiative's Storyboard. | Set the Initiative context and show its Epic columns. No hierarchy change occurs. |
| Product title link or Product Backlog breadcrumb in a deeper product view | Return to Product Overview. | Retain the selected product and its authoritative data. |
| Product Overview button in Personas | Return to the product's overview. | Close that product subview without changing Persona records. |

In Storyboard, the Initiative selector, Find stories input and Persona selector shall filter/navigate the displayed product work. All personas shall remove that persona filter; it shall not remove the user's security scope. A product persona describes a user archetype and is not an authorization role.

#### 4.4.3 Initiatives header and lane controls

The Initiatives menu shall open from the menu icon in the upper-left grid header of Product Prioritization.

| Entry | Availability | Immediate result | Confirmation/result |
| --- | --- | --- | --- |
| Add Initiative | Product management is allowed for the selected Product; disabled while the relevant operation is busy. | Open the shared Create Initiative popup under the selected Product. | Save validates the required name, fields and Product context. Cancel abandons creation. |
| Show Done / Hide Done | Available as a presentation action in the readable grid. The label reflects the current display state. | Reveal or remove the Done horizon column. | No server mutation, completion change or deletion. |

The Done column's close control shall perform the same Hide Done presentation action.

An Initiative lane shall provide its implemented up/down controls as the primary Epic-group prioritization command, alongside its object-action menu, when management/ranking conditions permit. Up/down shall be disabled at the applicable boundary, while busy, or when the neighboring row is not a permitted sibling under the same parent. A permitted operation shall persist the Initiative's order and reposition its Epic-bearing lane without changing the contained Epics' horizons.

Clicking the Initiative title shall open its shared popup. The lane's object menu shall additionally contain Storyboard, which opens that Initiative's Storyboard, plus the applicable shared-object entries defined below. The lane controls shall not imply that all readers may reorder or delete Initiatives.

#### 4.4.4 Storyboard toolbar menu

The Storyboard menu shall open from the menu icon beside the Initiative/filter controls.

| Entry | Availability | Result |
| --- | --- | --- |
| Product Prioritization | Available from the readable Storyboard. | Navigate to the selected product's prioritization grid. |
| Add Epic | Product management and child creation under the current Initiative are allowed; disabled while busy. | Open the shared Create Epic popup with that Initiative and initial Now horizon. Save is a separate authorized creation operation. |
| Show Done / Hide Done | Available as a presentation action; label reflects current state. | Reveal or remove the Done Story row in the Epic columns. This does not change the horizon or completion state of any object. |

Changing view through this menu shall preserve the selected product. The currently chosen Initiative shall supply the parent context for Add Epic; the action shall not infer another Initiative from the global delivery project.

#### 4.4.5 Object-action menus

The shared object menu shall open from the available Initiative lane action button, Epic card action button, Epic column-header action button or Story card action button. The clicked object shall supply the target identity; opening its menu shall not start a drag or change another selected object's fields.

| Entry | Objects/context | Availability | Immediate result |
| --- | --- | --- | --- |
| Storyboard | Initiative. | The Initiative is readable through its supported lane/menu entry point. | Select that Initiative and navigate to its Storyboard. |
| Edit Initiative / Edit Epic / Edit Story | The clicked supported object. | The object can be inspected. The word Edit does not imply every field is editable. | Open the shared object popup with its current field/control permissions. |
| Open Outline · [Sprint name] | Story in Storyboard with disclosed linked Sprints. | A supported proposed/admitted Sprint association is available. The entry shall identify Proposed or In Sprint where supplied. | Resolve the chosen association, establish its project/Sprint context and navigate to Outline. |
| Open Sprint Outline | Story in Storyboard with a candidate/assignment signal but no enumerated linked-Sprint entries. | The supported association can be resolved by the server. | Resolve and open an accessible associated Sprint. If none remains, show the supported error rather than navigate using an invented association. |
| Move / reprioritize | Epic or Story. | The object's move projection permits it. | Open the Move dialog, initialized from its current parent and horizon. |
| Split story | Story. | Product management and the object's split/delete eligibility are satisfied. | Open the Story split popup. No work is replaced until Save split succeeds. |
| Send to Outline | An eligible object exposed by the shared action; Epic/Story use the Now-horizon condition, while an eligible Task uses its supported handoff path. | The proposal/handoff projection and product-management conditions permit it. | Open the Project/Proposed Sprint handoff popup. Opening it does not admit work. |
| Remove proposal | Story with a current candidate/proposal indication and a valid project context. | Product management is allowed; unavailable while the relevant mutation is busy. | Submit proposal removal directly. This entry has no additional confirmation dialog in the current UI. |
| Delete | An eligible Initiative, Epic or Story exposed by its object menu. | Product management and the object's delete eligibility permit it. | Open the explicit destructive confirmation; do not delete on the first menu selection. |

Where the shared action is invoked for a Task, its supported Edit/Split task/Send to Outline/Delete actions shall follow the corresponding Task popup conditions. The Task list inside a Story currently opens the Task form directly; a separate Task-card menu shall not be claimed merely because the shared action handler supports that work type.

Removing a proposal shall update its corresponding proposal indicators and supported delivery/planning reads. It shall not delete the Story or use the product menu as an undisclosed way to change an already admitted Sprint's membership.

The In Sprint/Proposed card badge itself shall retain its status-text and tooltip role. It is not a hidden action menu: navigation to a Sprint Outline shall use the corresponding Story action entries.

#### 4.4.6 Move / reprioritize dialog

The dialog shall identify whether an Epic or Story is being moved. An Epic shall choose an Initiative parent; a Story shall choose an Epic parent. Priority shall use the supported Now, Next, Later and Done options. Choices shall remain within the available product context and subject to server validation.

Cancel shall close the dialog without persisting a move. Move to bottom shall submit the chosen parent/horizon destination with append semantics, not a hidden arbitrary insertion position. It shall require a selected parent and shall be disabled while busy.

The action shall use the same hierarchy, product/project, revision and recorded-work rules as the drag operation in §4.2. Results and failures shall use the same product mutation/reconciliation path.

#### 4.4.7 Split and delete confirmations

Split story shall show the source Story and start with two resulting Story rows. Each row shall require a name and provide the supported Persona and narrative inputs. Split task shall similarly provide resulting Task names and descriptions. The user may add result rows up to the supported limit of 50 and remove them while retaining at least two results.

The split popup shall explain its actual destructive outcome before Save split: the original object is replaced with new identities. For a Story split, its existing Tasks move to the first resulting Story; for a Task split, the resulting Tasks remain under the same Story. This operation shall not be described as retaining the original object's identity or duplicating all of its discussion/history into every result.

Cancel shall abandon the split. Save split shall require at least two named results and current server eligibility. Sprint-assigned or recorded delivery work that cannot be split through this product path shall be rejected rather than silently lose its history.

Delete shall name the source object and warn that it and its children will be permanently deleted. Cancel shall leave the branch unchanged. Only the second, explicit Delete confirmation shall submit deletion, and relevant controls shall be disabled while it is pending. The current product Delete operation is not an archive operation or a reversible menu toggle.

Current server checks shall protect branches containing Sprint-assigned or recorded Sprint work. An optimistic or previously displayed eligibility flag shall not override that protection at confirmation time.

#### 4.4.8 Send to Outline dialog

The dialog shall identify the source work and provide Project and Proposed Sprint selectors. The source's default/current project may initialize Project. Changing Project shall refresh its available Sprint choices and reset the previous Sprint selection. The view may select an available default Sprint, but the chosen destination shall remain visible before confirmation.

Sprint choices shall show loading/error states and the supported retry action. If no open Sprint is available for the project, the dialog shall say so and shall not offer an executable handoff to a nonexistent destination. Send to Outline shall require a resolved eligible Sprint and shall be disabled while busy or while Sprint choices are being fetched.

Cancel shall close without submitting the handoff. Confirming Send to Outline shall create the supported proposal for the chosen project/Sprint, retain the product hierarchy and update the corresponding proposal indicators. The dialog shall explicitly state that Add to Sprint in Outline is the separate admission action.

#### 4.4.9 Contextual creation and popup footer actions

Contextual Add Epic in an Initiative/horizon cell and Add Story in an Epic/horizon cell are direct controls, not entries in a global creation menu. They shall initialize the shared popup with that cell's parent and horizon. Add Epic shall not be offered in the Done cell through the current contextual creation control. The Story's Tasks area shall similarly provide + Task only when child creation is allowed; a new Story shall first be saved before its Task creation is available.

An existing object's popup may expose Delete, Split story/Split task, Send to Outline and permitted Task collaboration controls in its footer. These shall share the same operation semantics as their menu equivalents and the independent permissions in §7. A footer action shall not become available merely because the form has an enabled comment composer.

Save shall persist permitted object changes; Cancel shall abandon the pending editor input through its supported safeguards; a read-only form shall offer Close. If an unsent comment or unresolved submission blocks leaving the popup, the Leave this comment? interaction shall provide Stay or Discard and continue. A pending comment shall not be discarded while its submission is still being processed.

In Personas, + Persona shall open the supported create form, and selecting an existing Persona name shall open its form. A management-capable form shall provide Save/Cancel, while a readable non-editable form shall provide Close. These are form/navigation actions rather than an implied Persona deletion menu.

Select controls inside the shared object popup shall also have defined values and permissions:

| Selector | Choices and effect |
| --- | --- |
| Default project | Available product/project choices plus Not specified where supported. Changes remain draft until the authorized object Save; they do not independently hand off or admit work. |
| Priority | Now, Next, Later or Done for the supported Epic/Story fields. Saving changes that object's horizon; it does not convert product priority into Task workflow state. |
| Persona | The available business personas, governed by its read-only/full-access projection. Selecting a Persona does not assign a user role or grant security access. |
| Task Owner | Eligible recipients from the Task execution projection. The supported Ask Delivery Manager to route this Task option uses the handoff workflow; a Contributor's change requires its reason/confirmation interaction. |
| Task Workflow state | Current/permitted execution states from the server projection. It shall remain disabled when transition authority is absent or the Task is complete as required by the current controls. It shall not offer every configured project state as an unconditional transition. |

The full per-field permission rules in §7 shall govern these selectors regardless of the menu or card used to open the popup.

#### 4.4.10 Result and failure behavior

Navigation and Show/Hide actions shall not display a data-save confirmation. A mutation shall identify its pending or confirmed result through the existing product feedback. A visible menu entry shall not guarantee that a later server check succeeds.

Dialog validation failures shall retain the editable input and explain the relevant missing/invalid value. Rejected or uncertain server operations shall use the implemented product error/stale-view recovery. Reopening a menu shall not turn an uncertain mutation into a new successful operation or bypass the previous outcome check.

## 5. Sprint planning and lifecycle

### 5.1 Planning workspace

Plan shall use a two-region layout beneath its page heading. A relatively narrow Available Stories rail shall occupy the left side and a wider Sprint calendar shall occupy the right. The left rail shall stack the local Project selector, Initiative filter and Search Stories field above a vertically scrollable list of compact Epic entries; an expanded Epic shall reveal eligible Story cards within that rail. The main calendar shall place Previous, Today, Next, a Quarter/Year scale selector and the displayed period above a bordered date grid. The grid shall have a left project-label column, a shared time axis with month labels and horizontally spanning Sprint bars arranged in project rows. Bars shall show the Sprint name and state in the corresponding lifecycle color; the calendar shall scroll horizontally within its region.

Selecting a Sprint shall open a bordered detail panel directly below the calendar, without replacing it. The panel shall start with the Sprint name, project, dates and state. A Proposed Backlog label and provisional total shall sit above a lightly shaded area holding compact, narrow Story cards with their available estimate and proposal signals. A short commitment/achievement/completion summary shall sit below that area where authorized data exists. The available-work list and the selected-Sprint details shall scroll in their own regions. Specific project names, Sprint names, work keys, counts and point totals are data, not prescribed layout content.

#### 5.1.1 Layout and information hierarchy

Plan shall place Available Stories to the left of a Sprint calendar on a wide screen. The available-work rail shall contain the product label, local Project scope, Initiative filter, Story search and expandable Epic entries. EThe Available Stories collection shall be derived from Stories in the Now horizon of the applicable Product, preserving their Product → Initiative → Epic relationships. Stories shall be organized by their Product's Initiatives and, within each Initiative, by Epic. The Initiative selector shall filter these groups. Expanding an Epic shall reveal its eligible Now Stories in the established post-it format. Only the selected Epic shall be expanded at a time.

The calendar shall use one lane per authorized project. Each bar shall represent one whole Sprint from its start date through its end date, with its name and lifecycle state. The shared Sprint palette shall distinguish Draft in gray, Planned in blue, Active in amber, Completed in green and Cancelled in purple. Completed bars may include achieved points when the reporting projection permits them; missing values shall not be invented.

Selecting a Sprint bar shall highlight it, establish its project/Sprint delivery context and load the detail panel below the calendar. Selection shall not change Sprint dates, lifecycle state or membership. The detail panel shall show the Sprint's name, project, dates, state, Proposed Backlog and the available capacity/history summary. With no selection, it shall explain how to open a Proposed Backlog.

The selected-Sprint panel and available-work rail shall scroll within the workspace. The calendar shall retain a contained height when details are open. On narrower screens the regions may stack, retaining usable calendar scrolling and access to the same controls rather than stretching every Story into a full-width row.

#### 5.1.2 Scope and calendar controls

| Control and location | Choices and result |
| --- | --- |
| Project scope, available-work rail | All projects or one authorized project. The current choice shall be explicit. A change shall update both the calendar and available work, reset the previous Initiative/Epic selection and close its Story menu/inspection. It shall not change a Story's recipient project. |
| Initiative, available-work rail | All initiatives or an available Initiative in the current scope. A change shall filter Epic entries and reset the expanded Epic. |
| Search Stories, available-work rail | Filter eligible Stories by title and show the corresponding Epic entries. Search shall narrow discovery, without creating or reprioritizing work. |
| Previous period / Next period, above the calendar | Move the displayed period backward/forward by one selected Quarter or Year. This shall request the corresponding calendar interval, without moving a Sprint. |
| Today, above the calendar | Return to the period containing today and recenter the calendar on today. |
| Scale, above the calendar | Quarter or Year; Quarter shall be the initial scale. The toolbar shall identify the displayed quarter/year. Changing scale shall change the calendar interval and density, without changing recorded dates. |
| More Epics / More Stories / More projects, when offered | Append the next authorized result page to its own collection. A partial result shall not imply that no further work exists. |

For a Product owner, Plan shall discover Projects and Sprints through the intersection of Product ownership and Team-based Project participation. A visible Project must belong to a Product owned by the account, and the account must belong to the Project's single associated Team. The account must also have project_read and sprint_plan capabilities under its role and applicable policies. No separate Project membership or access grant is required. The All Projects choice shall include only Projects meeting these conditions. The Initiative selector shall draw from the Products associated with the authorized planning scope; membership in another Team shall not expose unrelated Product Initiatives or Sprints.

The local project choice may begin with the current delivery project. Selecting a Sprint while viewing All projects shall retain that explicit calendar scope. A local filter that excludes the previously selected Sprint shall not show that Sprint's detail panel as though it belonged to the new filter.

The calendar shall share the date-axis, clipped-bar, overlapping-bar and keyboard-selection conventions described in §10.2. Plan's scale choices remain Quarter and Year; the additional Week and Month choices belong to Timeline.

The active Plan route is the Sprint calendar workspace. Older private-scenario components and contract definitions do not establish a completed scenario-planning journey in this baseline.

### 5.2 Proposal and admission

A Sprint's Proposed Backlog shall be distinct from its admitted delivery backlog. Proposing a Story or removing its proposal shall require `sprint_plan` and shall retain the Story in the product model.

An eligible proposed Story may be added to the delivery Sprint through the supported admission flow. Admission shall establish the Story and Task delivery context, subject to project, product and Sprint validation.

A Story shall not be simultaneously admitted to incompatible ongoing Sprints. Historical memberships shall be preserved for reporting and shall not be confused with a current admission.

Tasks belonging to a Story outside an open Sprint shall remain inspectable through the Story editor, but they shall not be treated as live Board work. Removing work from active execution shall clear assignments where required by the supported return/carryover operation.

#### 5.2.1 Story cards and proposal dragging

Available and proposed Story cards shall show the same Story key/title, a provisional planning-estimate badge and a separately labeled derived Task estimate. Missing estimates shall use the supported placeholder; a partial derived estimate shall be identified as partial. A proposal marker shall disclose its Sprint name and project on hover. These signals shall not be confused with admission, completion or an independently editable delivery estimate.

A Story shall be draggable only when the server permits proposing it. The destination shall be an eligible Draft, Planned or Active Sprint bar, or that Sprint's Proposed Backlog panel, with `sprint_plan` in the applicable context. A Story already proposed to a Sprint may be dragged to another eligible Sprint, including a future Draft or Planned Sprint. The confirmed operation shall replace its existing proposal destination rather than create multiple simultaneous proposals. The Story shall remain in its original Storyboard location and priority. Proposal reassignment shall not be confused with transferring a Story already admitted into Sprint execution; admitted work shall follow its separate membership rules.
A completed/cancelled Sprint shall not become a proposal target because its bar remains readable.

Dragging shall retain a recognizable source and compact Story preview, highlight an eligible destination and identify the hovered Sprint/project. The hover summary shall show the resulting rough proposed points and unestimated-Story count, with an incomplete-total indication when applicable. It shall not represent a frozen commitment or convert points into capacity hours.

A valid drop shall submit the proposal operation. The Story shall remain in its original Storyboard position under the same Initiative, Epic and Now horizon, retaining its identity and relative rank. The proposal shall establish only a planning association with the destination Sprint and shall update the corresponding Proposed indicator. It shall not admit the Story or its Tasks into execution, start the Sprint, change Task workflow states or alter Product Backlog prioritization. Escape, cancellation and a drop outside a valid target shall clear the gesture without saving. Merely selecting or expanding an Epic shall not submit a proposal.

#### 5.2.2 Story menus and popup entry points

The action icon on a Story card shall open that card's menu without lifting it. These are the implemented entries; a card's proposal check is an information signal rather than a second menu.

| Source and entry | Availability and result |
| --- | --- |
| Available Story: Open Story | Open the shared Story popup under §7 only when that actor has Story-read authority. A Delivery manager may inspect the full Story only after it is proposed or admitted to a Sprint in a managed Project; limited available-work card information for proposing does not itself grant Story-detail reading. |
| Available Story: Proposed for: Sprint · Project | Show the current proposal as a disabled informational entry when one exists. Selecting/opening the menu shall not change the proposal. |
| Available Story: Propose to Sprint | Offer the currently selected, different Draft/Planned/Active Sprint when the Story is proposable and the Sprint permits planning. Submit the same proposal operation as a valid drop. |
| Available Story: Remove from Proposed Backlog | Offer when the Story has a removable proposal. Remove that proposal while retaining the Story in the product model. |
| Proposed Backlog Story: Inspect Story | Open the same shared read-only Story popup. An authorized Delivery manager may separately create Tasks under a proposed Story in a managed project; opening the Story does not itself grant Task execution authority. |
| Proposed Backlog Story: Remove from Proposed Backlog | Offer with `sprint_plan` and current Story proposal eligibility. Remove the proposal, without removing admitted Sprint membership through this command. |

Proposal actions shall be disabled while the affected operation is pending or its outcome remains unresolved. They are direct commands, without a separate confirmation dialog in this view. Dismissing a menu shall have no shared effect. Closing a Story popup shall follow its own unsaved-input safeguards; saving shall refresh the relevant Story/proposal representations without changing the surrounding calendar scope.

Admission shall use Outline's separate + Sprint control (§6.2), rather than treating a Plan drop or proposal menu entry as admission.

#### 5.2.3 Totals, confirmation and recovery

The selected Proposed Backlog shall show compact Story cards, a rough provisional-point total and the count of unestimated Stories. It shall identify an authorized subset when the provided total is incomplete. Derived Task points, provisional points, capacity hours and committed/achieved history shall keep their separate labels and meanings.

Proposal submission may update the view provisionally. A confirmed response shall reconcile the affected source/destination proposals and totals. Rejection shall restore/reload the relevant current data; an unconfirmed response shall remain visibly unresolved and offer its supported Retry path using the same operation identity. Repeated clicks shall not create duplicate proposals or silently repeat an uncertain operation as a new one.

Calendar, Epic list, Story list and selected-Sprint reads shall expose their own loading, empty, failure and supported Retry states. A refresh failure with retained calendar or detail data shall be indicated as stale rather than presented as a freshly confirmed result.

### 5.3 Lifecycle and permissions

Sprint states are Draft, Planned, Active, Completed and Cancelled.

| Operation / visible control | Required capability | State condition and result |
| --- | --- | --- |
| Enter Plan and inspect permitted plans | `sprint_plan`, alongside project access | Apply the planning-role and project-participation conditions below. |
| Propose/remove Stories and supported admission actions | `sprint_plan` | Apply the Story, recipient-project and open-Sprint conditions for the operation. |
| Create Sprint, calendar toolbar | `sprint_create` | Offer when an authorized project permits creation; a confirmed creation produces a Draft. |
| Edit, selected-Sprint header | `sprint_create` and applicable field permissions | Draft or Planned; edit name, goal or dates. |
| Mark Planned, selected-Sprint header | `sprint_create` | Draft → Planned. |
| Start, selected-Sprint header | `sprint_start` | Planned → Active, after kickoff validation. |
| Complete, selected-Sprint header | `sprint_complete` | Active → Completed. |
| Cancel Sprint, selected-Sprint header | `sprint_complete` | Draft, Planned or Active → Cancelled. |

A readable plan shall not make its Sprint record editable. Ineligible lifecycle buttons shall not be offered as enabled commands, and pending saves shall disable repeated submissions. Completed and Cancelled records shall remain readable without acquiring the open-Sprint editing actions.

The Plan perspective shall be available to the recognized Product owner, Delivery manager and Project administrator responsibilities when their current permissions and project participation permit it. A capability name alone shall not bypass those business-role requirements.

Sprint record/lifecycle commands shall be direct buttons in the selected-Sprint header, with the dialogs below. A calendar bar's selection gesture shall not be described as an additional hidden action menu.

#### 5.3.1 Create and edit Sprint dialogs

Create Sprint shall open a dialog containing Project, required Sprint name, Sprint Goal, required Start date/End date and the Project's associated Team (read only). Project choices shall be limited to eligible creation projects. Changing Project shall show its single associated Team without offering independent team selection.

The initial dates shall cover fourteen inclusive calendar days from the current calendar focus. Creation shall require a nonblank name, a project with exactly one associated Team and valid ordered dates. A Project without its required Team association shall display an Administration prerequisite rather than create an invalid Sprint.

Close shall abandon an unsaved creation. Create shall submit once, show pending/error feedback and retain the draft on failure. On confirmation, the dialog shall close, select the created Sprint and display its start period. An unconfirmed creation retry shall retain its operation identity to avoid creating a second Sprint.

Edit shall open the same Sprint-record operation for the selected Sprint, prefilled with Name, Sprint Goal, Start date and End date. It shall not expose Project or the Project-associated Team as mutable fields in this dialog. Close shall discard the local draft; Confirm shall validate and submit the supported fields with the current revision. Failure shall remain in the dialog with its draft and error; opening the dialog alone shall not save.

#### 5.3.2 Calendar date handles

Plan shall expose a Sprint start/end resize handle only for a Draft or Planned Sprint with current `sprint_create` authority and permission for that date field. A boundary clipped outside the displayed calendar interval shall not present a misleading resize handle. Date handles shall be unavailable during a Story drag or a pending Sprint save.

Dragging a handle shall preview the resulting dates in whole-day increments, prevent the start from passing the end and save the changed boundary on release. Escape or pointer cancellation shall abandon the preview. A focused handle shall also support Left/Right for one-day adjustments and Shift+Left/Right for seven-day adjustments, with the same boundary validation and save authority.

The gesture shall edit the Sprint record through the same authorized operation as Edit. It shall not move the entire bar, alter other Sprints, change membership or require an extra lifecycle transition. A rejected change shall restore the prior dates; an unconfirmed save shall be marked unresolved and use the supported Retry operation.

#### 5.3.3 Lifecycle confirmations

Mark Planned, Start, Complete and Cancel Sprint shall each open a dialog naming the action and selected Sprint. The explanation shall distinguish finalizing planning, freezing the admitted kickoff baseline, retaining delivery history on completion and cancellation without work deletion. Close shall leave state unchanged; Confirm shall submit the corresponding transition once.

The server shall validate the current Sprint revision, source state and action capability. Rejection shall retain an actionable error in the dialog. A readable action dialog or a `sprint_plan` grant shall not substitute for `sprint_create`, `sprint_start` or `sprint_complete`.

### 5.4 Baseline and completion

Starting a Sprint shall require admitted Tasks with estimates and eligible owners. A proposal-only Sprint shall not start as though its proposed points were committed. Missing estimates, missing/invalid ownership or unavailable kickoff context shall block Start with the supported validation message.

Starting shall capture the frozen baseline from admitted Tasks and record the lifecycle transition. Remaining proposals shall not become committed merely because Start succeeds. Later membership and estimate changes shall be retained separately from the original commitment.

The UI shall distinguish proposed estimates, admitted scope, committed Task points and achieved Task points. Sprint completion shall retain recorded history and shall not count unfinished Tasks as achieved points.

Carryover and a later admission shall preserve work identity and shall not retrospectively rewrite the previous Sprint's baseline. Completion and cancellation shall not delete the underlying Stories and Tasks.

Capacity and history summaries shall disclose unresolved inputs rather than invent a conversion or present missing evidence as zero.

Where capacity access permits it, the selected-Sprint summary shall identify team allocation hours and its available percentage, with supporting hover information and unresolved-input explanations. Where history access permits it, committed points, achieved points and recorded completion shall appear together in a compact line. A missing optional summary shall not grant capacity or report access through Plan.

#### 5.4.1 Sprint story-point capacity

Each Sprint shall have an editable story-point planning capacity, initially 30 points. An authorized Delivery manager for its Project may change the capacity whenever needed using the current Sprint revision. Plan shall show the admitted Tasks' total story points against this capacity as both numbers and a percentage: **green** at 0–90% inclusive, **yellow** above 90% through 100%, and **red** above 100%. A zero or otherwise unavailable denominator shall be shown as unavailable, not a fabricated percentage. This is an advisory indicator: exceeding capacity shall not block proposal, admission or execution. Missing Task estimates shall be identified as incomplete accounting; provisional Story estimates shall not be added to admitted Task points. Point capacity shall not be converted into hours or affect Team–Project time percentages.

## 6. Delivery Outline and Board

### 6.1 Shared delivery visibility

Members authorized to read a project shall see the same admitted Sprint work regardless of which person owns each Task. Assignment shall control execution actions, not the discovery of other teammates' Sprint work.

Delivery Epics, Stories and Tasks shall inherit project access. A Delivery manager shall read Story details only when the Story is proposed or admitted to a Sprint in a Project they manage; limited planning-card discovery shall not broaden this authority. Per-item audience classifications shall not split a Sprint into different visible Task sets for different team members.

Collection reads shall enforce the selected project/Sprint boundary. Write operations shall separately enforce the requested action, field, ownership and current-state restrictions.

#### 6.1.1 Shared layout and Sprint selection

Both Outline and Board shall place a compact perspective title beneath the workspace breadcrumb and the Sprint selector immediately below that title. Their primary work regions shall fill the remaining content area and use contained scrolling. Cards shall be small bordered rectangles with a readable key, short title and compact status or estimate signals rather than full-width detail panels. Counts, work keys, Sprint names and card quantities shall reflect loaded data and permissions, not fixed sample values.

Outline shall use a narrow left rail for the Sprint goal and proposed Product backlog Stories, alongside a much wider admitted-work matrix headed User Stories and Tasks. A Story shall occupy the left cell of each matrix row and its Tasks shall appear as compact cards arranged horizontally to the right, with a contextual + Task action at the row edge. The proposed-work rail shall stack its cards vertically and provide Review in Plan below them. The matrix shall scroll vertically, while long Task rows shall retain horizontal access to additional cards.

Board shall use side-by-side workflow columns beneath the Sprint selector. Each column shall have a saturated workflow-color header carrying the state name and visible Task count, with a matching lightly tinted body containing a compact two-card-wide grid. In the standard workflow, backlog appears gray, in_progress amber, review purple and done green. A single slim footer below the columns shall display workflow counts on the left and personal-arrangement status on the right. The columns shall fill the available height while retaining their own card scrolling.

Both views shall keep the workspace/project/Sprint orientation and expose the Sprint selector below their page title. The selector shall remain present when no Sprint is selected, so Outline shall not require a visit to Board to choose its scope. With no project, the view shall provide the supported project-selection entry; with no Sprint, it shall show Select a sprint without loading an unrelated Sprint's work.

The selector shall show active/current Sprints first, followed by the remaining available Sprints in descending date order, with dates alongside names. It shall exclude future-start Sprints from delivery discovery. Search sprints… shall open the searchable Sprint chooser; Load more sprints shall append another page without choosing one. Loading/error/empty entries shall not act as selectable work. Retry shall preserve the current context.

A confirmed selection shall establish the chosen project/Sprint context for the delivery perspectives. Selecting a Sprint shall not admit work, change assignments or edit lifecycle state. Switching between Outline and Board shall retain the selected Sprint where accessible.

### 6.2 Outline

#### 6.2.1 Layout, cards and estimates

Outline shall show the selected Sprint's admitted Stories and their child Tasks. A narrow left rail shall contain the Sprint goal and Product backlog items available for admission. The main matrix shall use User Stories and Tasks headings, one admitted Story per row, and that Story's compact Task cards to its right. Long Task rows shall scroll horizontally; the main work region shall scroll vertically within the page.

The Story title shall open the shared Story popup. A Task title shall open the shared Task popup. The Story popup's child Task area shall provide the same Task popup and eligible + Task creation entry; it shall not create a second set of Story/Task forms or allow a Contributor to bypass field restrictions by entering through the parent.

Story cards, including proposed cards in the left rail, shall preserve their Product Backlog/Storyboard horizon and completion styling. Admission shall not recolor a Story into a new priority scheme. Each Story row shall identify its key/title and delivery/completion signal. Task cards shall retain the established Task styling, key/title, point estimate, recorded completion percentage and completion marker where available.

The estimate badge on an admitted Story shall be derived from its Tasks. The matrix header shall show the corresponding Sprint Task-point total, and proposed Story cards shall show the available derived estimate. An absent estimate shall remain visibly unestimated, rather than being substituted with zero or an editable parent delivery total.

Tasks assigned to the signed-in Contributor shall use the same border color with a thicker border. This shall make ownership evident without introducing a conflicting status or priority palette.

#### 6.2.2 Menus and contextual actions

| Trigger and entry | Availability and result |
| --- | --- |
| Story/Task title | Open the shared object popup with its independent read/edit permissions and Task-only comment permissions. A readable Story title shall not expose a Story comment composer. |
| Admitted Story/Task action icon: Edit Story / Edit Task | Open that same permission-aware popup. The entry label shall not authorize every field in it. |
| Admitted Story/Task action icon: Activity and attachments | Open the selected canonical item's contextual history/attachment detail. The panels shall remain mutually exclusive and uploads disabled as specified in §7. |
| Admitted Story action icon: Remove from Sprint | Offer only when the current projection permits membership removal from the open Sprint. Submit the Story/Task membership removal and return the Story to proposed work; retain its Epic and underlying work identities. |
| + Task, at an admitted Story row or available through a proposed/admitted Story in its shared popup | Offer to an authorized Product owner or Delivery manager under the applicable content/planning and managed-project conditions. The Delivery manager may create a Task on a proposed or admitted Story in a managed Project while the Story itself remains read only. Open the shared Task creation popup with the Story parent fixed; Save creates the Task, while Cancel/Close does not. |
| Proposed Story: + Sprint | Offer with `sprint_plan` for the selected Draft/Planned/Active Sprint. Admit that Story and its child Tasks through the separate membership operation. |
| Proposed Story action icon: Remove proposal | Offer with proposal-management authority. Remove availability/proposal through the supported command without deleting the Story, changing its Epic or removing already admitted work. |
| Review in Plan, below proposed work | Navigate to Plan in the current context when proposed-work data is available. It shall not submit a proposal or membership change by navigation alone. |

The menu shall be anchored to the clicked card. Dismissing it shall not change work. Remove from Sprint, + Sprint and Remove proposal are direct commands in this view; they shall not be described as opening unimplemented confirmation dialogs. Membership/proposal actions shall be disabled during an affected pending operation.

Admission shall validate the current Story/Sprint revisions, recipient project, child relationships, open Sprint state and conflicting ongoing membership. A successful admission shall move the Story from proposed work into the matrix with its Tasks and update the Sprint totals. Removing admission shall remove that Story and its Tasks from this Sprint's delivery views while retaining the product structure and historical accounting. Neither command shall rewrite the frozen kickoff baseline.

#### 6.2.3 Interaction limits and recovery

The current Outline matrix shall use its title, action-icon and + Sprint/+ Task controls for these operations. Its card positions shall not imply supported drag reparenting, Task prioritization. Stories proposed in the left side column of the page allow arbitrary admission by dragging  them in the Usr stories Column. A valid drop performs the same admission operation as + Sprint. Once dropped Its associated Tasks appear automatically in the adjacent Tasks area. The Stories dropped in the board always retain their Epic, priority and identity.

The work matrix, Sprint goal/totals/permissions and proposed-work collection shall have distinguishable loading/failure states. A failed totals refresh shall retain the displayed Stories, Tasks and selection with an explanation. A proposed-work denial shall show its unavailable state without exposing restricted candidates; a recoverable load failure shall offer Retry.

Where further collection/branch pages are available, Load more or the named branch continuation shall append them. A membership/save failure shall retain or reconcile the source work and show its error instead of claiming a successful move. Supported successes shall refresh the affected cards, totals and proposal representation while retaining the current project/Sprint.

### 6.3 Board

#### 6.3.1 Layout and workflow meaning

The Board shall show Tasks from the selected Sprint under configured workflow columns. Backlog is a Task workflow state for admitted work that has not yet begun; it is not the product backlog or the Proposed Backlog.

Story admission and Task state shall remain related but distinct. A proposed Story outside the Sprint shall not place its Tasks on the execution Board merely because those Tasks have a Backlog status.

The supported workflow states are `backlog`, `in_progress`, `review` and `done`, with the established gray, amber, purple and green styling respectively. Project workflow rules shall configure allowed transitions **among those four states**, not add other states. Readable Tasks shall remain visible under their corresponding state; unknown states shall be treated as data errors rather than silently omitted.

Columns shall share the available width proportionally, retain a usable minimum width and overflow horizontally on narrow screens. Each column shall contain a compact two-card-wide post-it grid and its own vertical scrolling. The board shall occupy the space beneath the Sprint selector down to a compact bottom strip, without a repeated Sprint title or a separate introductory explanation occupying that work area.

A column header shall show its status and displayed-card count and act as the collapse/expand button. Collapsing a column shall change personal presentation without changing Task state. The footer shall keep workflow counts and Personal arrangement status on the same bottom line; it shall remain outside the card-scrolling regions. Counts and status text shall not reserve an additional large header area.

Cards shall use the shared post-it presentation and show the Task key/title, available point estimate and recorded completion percentage. The completion percentage shall appear in the upper-right corner of the card as a read-only indicator; it shall not be directly editable on the card. Completed Tasks shall retain their completion mark; blocked Tasks shall show the red Blocked signal. Any associated blocker message shall remain available through authorized Task inspection. Workflow color, completion percentage and blocker state shall retain their different meanings.

The Board shall always serve as the daily standup and Task execution surface; there shall be no separate standup mode. An authorized Delivery manager shall be able to update any eligible Task in a managed Project/Sprint through the shared Task popup or applicable card-menu actions: change completion percentage through the Task form, move between permitted workflow states, set Done, manage blockers and write comments. A Contributor shall receive the same execution controls only on assigned Tasks, with separately permitted comments on other accessible Tasks in Review. The Product owner shall not receive any development-progression controls. Drag-and-drop shall remain the primary workflow movement interaction; keyboard/menu controls and the shared Task form shall provide equivalent authorized outcomes. Confirmed operations shall update cards and counts without replacing the surrounding Sprint context.

#### 6.3.2 Selection, menus and inspection

An ordinary card click shall select it and open the same shared Task popup used by Outline. Enter or F2 on a focused card and Inspect in its menu shall open that popup as well. Modifier selection shall allow the supported multi-selection without implying an atomic bulk workflow move.

The card action icon and card context-menu gesture shall open the same contextual Task menu. The menu shall expose the operations applicable to the Task and permitted for the current user, including Move to status and Inspect, together with supported actions such as Done/Reopen, Set/Resolve Blocker, Reassign, Accept/Refuse Task and Split Task when eligible. Each operation shall use the same authorization, revision checks, confirmation requirements and domain behavior as its equivalent shared-popup action. Actions requiring a form shall open the corresponding form rather than introduce an independent editor. Dismissing the menu shall not mutate the Task.

The popup shall use the per-control permissions in §7 and the Task responsibilities in §6.4. A Product owner who can open the Task shall not thereby acquire execution rights. Comments, blocker handling, reassignment and handoff responses shall use their own popup controls and separate confirmation and input requirements.

#### 6.3.3 Dragging and completion confirmation

The server shall supply each readable Task's drag eligibility and permitted status destinations. Missing or stale eligibility shall leave the Task inspectable and non-draggable until refreshed. The drop operation shall check current authority and revisions again.

Eligibility shall match the current Task revision/state and workflow-rules revision. For Contributors, draggable owned Tasks shall have a visibly thicker border and an available drag handle; an inspectable teammate's Task shall not present the same movement affordance. Delivery managers may move other Tasks only where their own server projection permits it.

Pointer dragging shall require the activation threshold and shall leave embedded menu controls usable. The keyboard drag handle shall support Space to lift, directional movement between destinations, Space to drop and Escape to cancel. Valid destinations shall be distinguishable from an invalid hovered destination, with a compact preview and recognizable source card.

A drop shall change the selected Task's workflow state through a permitted transition and, when entering or leaving `done`, shall also enforce the coupled completion percentage in §3.4. Dropping on another card shall use that card's workflow column as the destination, without introducing relative Task rank. A drop in the source column, outside the Board or on an invalid destination shall not save a new position/state.

Moving into a Done state or reopening from a Done state shall open Confirm Task completion. The explanation shall identify completion or reopening; Cancel shall leave the confirmed Task unchanged, and Confirm shall submit the transition. Completion/percentage updates shall follow §3.4: confirming `done` sets 100%, while reopening requires a percentage below 100; no visual placement alone establishes a successful update.

#### 6.3.4 Settlement, personal state and recovery

During submission, the Board may show the Task provisionally in its target column with Saving… feedback. A confirmed result shall update its status, revision, completion indicators and workflow counts, and refresh relevant delivery summaries. No within-column drop shall create a shared Task rank.

Rejection shall retain/reconcile the confirmed placement with a message. An unknown result shall stay unconfirmed and block a conflicting new move until the supported Refresh status recovery establishes its outcome. The presence of a provisional target card shall not imply that the server committed it.

Personal arrangement persistence shall report its own status and unavailable state separately from a shared workflow save. A failure to load preferences shall not change shared work. A Board/page load failure shall offer Retry while retaining the current scope; Load more shall append the next work page when available. A completed/otherwise closed Sprint may remain inspectable while its execution projection prevents new moves.

### 6.4 Task responsibilities

Each permitted action requires the corresponding capability, resource relationship and current workflow/Sprint state. **Task content and Task execution are separate authorities.**

| Task or Story operation | Product owner | Delivery manager | Contributor / other team member |
| --- | --- | --- | --- |
| Read Task in authorized delivery scope | With applicable project access | Managed Project/Sprint | Authorized Project/Sprint |
| Edit Task title, description and completion criteria | Permitted on eligible Tasks | Permitted on eligible managed Tasks | Not permitted |
| Split Task | Permitted when eligible | Only with separately authorized split authority | Not permitted |
| Edit Task delivery point estimate | Read only | Permitted on eligible managed Tasks | Read only |
| Change Task workflow state, completion percentage or Done | Not permitted | Any eligible Task in a managed open Sprint | Assigned Task in an open Sprint only |
| Set/resolve Task blocker | Not permitted | Any eligible Task in a managed open Sprint | Assigned Task in an open Sprint only |
| Change Task ownership via general editor | Not permitted | Permitted with eligible recipient | Reassign own Task through the confirmed handoff workflow |
| Accept / refuse pending reassignment | If personally the authorized recipient | If personally the authorized recipient | If personally the authorized recipient |
| Write Task message | Own assigned Task or another accessible Task in Review | Any accessible Task in managed Project/Sprint | Own assigned Task or another accessible Task in Review |
| Edit Story content | Permitted on owned Product | Not permitted | Not permitted |
| Read proposed or admitted Story | Product ownership/access | Proposed or admitted to a Sprint in a managed Project | Authorized delivery scope, read only |
| Create Task beneath Story | With Product content authority | Proposed or admitted Story in a managed Project | Not permitted |

Stories shall be read-only to Delivery managers and Contributors; **Stories shall have no comments**. A Delivery manager may create more Tasks under an eligible proposed/admitted Story without editing the Story. A Delivery manager may administer execution for multiple Teams/Projects but may not manage workspace-wide team/project associations or availability. For Contributors and Product owners alike, another person's Task permits comments only when it is in Review and they have access; the Delivery manager's managed-Task commenting authority is the explicit exception.

## 7. Popup editors and collaboration

### 7.1 Common editing forms

The display/edit popup for an object type shall be a shared application component. Product Backlog, Plan, Outline, Board, For You and supported report drilldowns that open the same object shall reuse that object's form definition and field/action components. A different entry point may supply context and permitted actions; it shall not introduce an independently maintained alternative Story or Task form with different field meanings or authorization rules. Timeline's inline Sprint summary shall lead to Outline/Board for the corresponding work inspection, as described in §10.

Opening a readable item shall not require navigation away from its surrounding canvas. The shared form shall receive the canonical object identifier, current record/revision, relevant product/project/Sprint context and the available server permission projections. Related-object navigation shall retain these identities rather than create an editor-specific copy of the work.

Administrative dialogs and object-specific creation/split/handoff dialogs may have their own purpose and required inputs. Reuse shall apply to the same object and operation; it does not require every unrelated business operation to be placed in one universal dialog.

The editor shall display only actions and fields supported for that object and the current server security decisions. Readability shall not be mistaken for edit authority.

Comments (where supported), activity history and attachment information shall remain associated with the canonical object. Stories shall not have comments. The activity and attachment detail panels shall be mutually exclusive. The form does not require inspector field personalization, a two-object comparison mode or item-visibility controls.

#### 7.1.1 Permissions belong to individual controls

A popup shall not have a single edit permission that implicitly enables every field and action. Each control shall respect the action, field or relationship it operates on, together with the actor's role, ownership, resource context and current workflow/Sprint state.

| Control group | Required permission treatment |
| --- | --- |
| Readable object identity and field values | Disclose only values the applicable resource/field read scope permits. Permission to open the popup shall not reveal a separately unreadable value. |
| Content inputs | Enable only the content fields approved by the server's editable-field projection and applicable business-role rules. |
| Persona selection | Apply its dedicated read-only/full-access projection and the recognized Product owner restriction. |
| Derived estimates and other calculated values | Remain derived/read only; a general edit grant shall not turn a parent roll-up into an independent delivery estimate. |
| Task point estimate | Apply the supported delivery-estimate authority. Opening a Task from Product Backlog shall not grant point-estimate editing there. |
| Owner, workflow state, percentage and completion | Use their separate execution permissions, eligible recipients/transitions and open-Sprint/ownership conditions. One allowed execution field shall not enable the others. |
| Comment composer and Send | Apply comment authority independently of content editing. A user may be unable to change the title while still being able to comment. |
| Blocker action | Require the corresponding Task execution authority. Setting a blocker shall require a Yes/No confirmation. A reason may be entered but shall not be mandatory; the operation shall create a flagged Task message regardless. |
| Reassignment action | Require an eligible recipient and the applicable Task reassignment authority. The pending reassignment state and original assignee shall be recorded on the Task. |
| Accept Task / Refuse Task | Require the pending reassignment to concern the current recipient and still match the current Task revision/state. |
| Child creation, split, move, handoff, proposal removal and delete | Evaluate the relevant action and parent/destination conditions individually. The presence of the popup shall not authorize all footer or menu actions. |
| Activity and attachment controls | Respect their collection/detail read authority. Disabled uploads shall remain disabled even for a user who may edit content. |
| Save / Cancel / Close | Save shall require a supported authorized change and valid inputs; cancellation and closure shall follow the pending-operation and unsaved-input safeguards. |

The form may therefore contain editable, read-only, unavailable and omitted controls at the same time. Unreadable values shall be omitted or presented through the supported unavailable state. Readable values without edit authority shall remain readable with editing disabled. An unconfirmed or stale permission shall not be treated as an allow decision.

Pending saves, uncertain outcomes and missing prerequisites may also disable controls. Their presentation shall distinguish those temporary conditions from a confirmed permission denial where the implemented feedback supports that distinction.

#### 7.1.2 Consistent roles across every entry point

The Task responsibility matrix in §6.4 shall apply to the shared popup wherever it is opened. For example, an authorized Product owner may edit Task content while execution controls remain read only; a Delivery manager may operate permitted content and execution controls; a Contributor may have read-only content, editable execution on an owned open-Sprint Task, and independent comment/review controls.

Opening the same Task from Board, Outline or For You shall not expand or reduce those rights merely because the host view has a different title or menu. A contextual restriction shall be reflected explicitly in the corresponding control and enforced by the receiving server operation.

Permissions for the product boundary, delivery/project boundary and specific mutation shall retain their different meanings. Reusing a popup shall not transfer a product-level permission into unrelated project execution authority.

#### 7.1.3 Submission and authoritative enforcement

The editor shall submit only intended changes to fields that are currently eligible for editing, using the relevant revision and operation identity. A disabled field shall not be included as a hidden side effect of saving another field. An independently permitted comment shall not require changing or saving otherwise read-only object content.

The server shall revalidate the actual action, changed fields, ownership/state constraints and revisions when applying the operation. Enabling an HTML control through browser tools, opening a shared popup from another view or reusing an old permission projection shall not bypass those checks.

A successful response shall update the same underlying object's representations through the supported reconciliation and invalidation flow. A stale, denied or uncertain result shall retain the supported recovery state rather than claim the whole form was saved. Separate comment, blocker, reassignment and content operations shall retain their own confirmation/outcome behavior.

### 7.2 Comments

Readable comments shall be available on authorized Epic and Task forms, but **not on Stories**. A message shall store its owning Epic/Task identifier, author, text, creation time and applicable message flag. Author usernames shall be resolved without making another person's message private to its author.

Submission shall require non-empty validated content and current comment authority. A confirmed comment shall appear in the relevant discussion; a failed or uncertain submission shall not be shown as successfully saved.

Messages shall support the following distinctions:

- **Ordinary:** A regular comment without a special message flag.
- **Blocker:** A message marked with the blocker flag, created when a Task is marked blocked.
- **Review:** A message marked with the Review flag, available only while its Task is in the Review workflow state.
- **Reassignment:** A Task message marked with the Reassigned flag and containing the mandatory reason for the handoff.

Message flags shall be part of the message itself. They shall not create independent notification records or introduce a separate message lifecycle.

The requirements do not include an @mention parser or mention-triggered notifications.

### 7.3 Blockers

An authorized user shall be able to mark an assigned/managed Task blocked through the red blocker action at the bottom of its shared popup or through an eligible Board card action. Activating Blocker shall open a compact confirmation form with an optional reason and Yes / No actions. No shall cancel without a mutation.

Confirming Yes shall atomically set the Task's Boolean blocked flag, create a Task-owned message carrying the red [blocker] flag, and record activity. If a reason was supplied, it shall be included in the message; otherwise the message shall record that the Task was marked blocked without requiring an explanation. The Task header and Board card shall show the blocker indicator. The flagged message is attached to the Task, never to the parent Story.

Resolving the blocker shall clear the Task flag without deleting or rewriting the historical blocker message. All authorized members of its participating delivery team shall discover blocker information through direct Task/message queries in For You (§8). No separate notification record, notification status or notification delivery operation shall be required.

### 7.4 Reassignment and handoff

An authorized Contributor shall be able to reassign an owned Task to an eligible recipient through the Task popup. The general Task content editor shall not expose unrestricted ownership editing to Contributors.

Contributor-initiated reassignment shall open a compact confirmation form with a mandatory, nonblank reason and Yes / No actions. A Delivery manager changing ownership through the independently authorized owner control shall not require this handoff confirmation. Confirming Yes shall atomically create a Task-owned message containing the reason with `flag = 'reassignment'`, update the recipient and pending-reassignment fields and record the activity. No Story comment or separate notification/handoff entity shall be created.

Reassignment shall be represented by the Task's ownership and pending-reassignment fields:

- The Task's assignee shall become the selected recipient.
- A pending-reassignment flag shall indicate that the recipient has not yet accepted or refused the assignment.
- The original assignee's identifier shall be retained on the Task while the reassignment remains pending.

The operation shall validate the recipient and record the ownership change in Task activity history.

An eligible Delivery manager shall be available as the recipient when the Contributor cannot identify the person who should perform the work. The system shall not select an arbitrary inaccessible account.

A pending recipient shall have **Accept Task** and **Refuse Task** actions.

- **Accept Task:** Confirm the recipient as the Task owner and clear the pending-reassignment flag and original-assignee reference.
- **Refuse Task:** Return the Task to the original assignee and clear the pending-reassignment flag and original-assignee reference.

A reassignment may remain pending indefinitely until the recipient accepts or refuses it. No automatic expiration or forced resolution shall occur.

Throughout this pending period, the Task shall belong to the recipient's assigned Task pool and be included in that recipient's workload. The previous assignee shall not simultaneously be counted as the current owner.

The Task header and relevant delivery views shall display the green Reassigned indicator while the reassignment is pending.

Task flags shall remain independent. A Task may be both Blocked and Reassigned, and changing one flag shall not implicitly modify the other.

For You shall expose pending reassignments directly from the corresponding Task records. No separate handoff notification entity shall be required.

### 7.5 Reviews and attachments

Accessible Task work in Review shall be open to the supported team review comments, including comments by Contributors other than the assignee.

A Review comment shall be a message carrying the purple Review flag. Review messages shall be available only when the associated Task is in the Review workflow state.

The Review flag shall distinguish these messages from ordinary comments and blocker messages. It shall not create a separate Review entity or notification record.

For You shall retrieve the applicable Review messages directly from the Task's messages, respecting the Task's current workflow state and the user's delivery access.

Attachment information and the approved collection read shall remain available where authorized. Attachment uploads remain disabled in this demonstration.

## 8. For You

For You shall be the signed-in user's delivery hub. It shall follow delivery/project access rather than grant content merely because an account has signed in.

For You shall be a **read-only projection of authorized Task, Sprint and message data**, with the supported Task editor and handoff actions available through their existing controls. It shall not maintain a separate personal-attention or notification dataset.

**Your Tasks** shall contain the user's assigned Tasks in open Sprints, grouped into compact Sprint columns. Cards shall reuse Board status styling and ownership signals. Selecting a Task shall open the common editor in its delivery context.

Tasks undergoing reassignment shall appear in the current recipient's assigned Task pool, even when acceptance remains pending. They shall remain there until the recipient accepts or refuses the assignment. A refusal shall return the Task to its original assignee's pool.

A bounded **Messages** column shall sit alongside the Task groups. It shall combine the following information from existing Tasks and messages:

| Source | Presentation and scope |
| --- | --- |
| Blocked Tasks and blocker messages | Show blocker information from participating delivery Sprints to authorized team members, using the red Blocker indicator. |
| Pending reassigned Tasks | Show Tasks currently reassigned to the user, with their pending state and green Reassigned indicator. Delivery managers shall see the coordination information permitted by their project responsibilities. |
| Review messages | Show relevant purple Review messages while their associated Tasks are in Review, subject to the user's project access and collaboration context. |

Entries shall identify their corresponding Task and relevant author or assignee where applicable. Message entries shall use their recorded creation time; Task-state entries shall use their corresponding recorded activity time for chronological presentation.

For You shall not create or maintain copies of these messages or Task states. Its content shall be obtained by querying the authoritative records and applying the relevant access, ownership, Sprint and workflow conditions.

A change to a Task flag, assignment or message shall become visible through the normal data refresh and invalidation flow. No second operation shall be required to synchronize a notification state.

Relevant delivery charts shall follow the Task groups (use a reduced version of the burndown chart). Their Sprint title shall offer entry to the corresponding delivery context. This hub shall not duplicate Pulse's full historical reporting interface.

For You shall not introduce independent notification records, read/unread state, snoozing, dismissals, notification preferences or a separate notification lifecycle. Recently visited objects, generalized reminders, arbitrary notification stacks and a broad personal dashboard of statistics are not required.

## 9. People and capacity

### 9.1 Context and presentation

People shall require an authorized team and time interval. The available time controls shall support week, Sprint, month and custom-range contexts, with chronological period navigation where choices are available.

Authorized member lanes shall present workload and allocation information. The People/Work presentation choice shall organize the available member and project/work allocation records without changing those records merely to change the view.

A read-only capacity posture shall permit inspection but not enable allocation changes. An editing posture shall still require the relevant resource-specific authorization for each write.

### 9.2 Allocation operations

The authorized allocation forms shall support creating, editing and deleting eligible allocations by the Workspace administrator. An allocation shall identify its member, project, covered interval, weekly rate and associated work where applicable. Delivery managers and Product owners shall not change cross-project allocation or member-availability records.

The supported write path requires whole Monday–Sunday weeks. Overlapping allocations for the same person and project shall be rejected by that path. An edit shall use the current allocation revision; changing the member of an existing allocation shall not be disguised as an ordinary rate/date edit.

The UI shall show confirmed results and distinguish default project allocations from recorded allocation overrides. Deleting an override shall not falsely present the underlying default as deleted.

### 9.3 Units and limitations

Capacity shall use one availability pool per person; membership in several Teams or Projects shall never multiply available time. The Workspace administrator shall configure the default working-week hours and may record member-specific custom availability periods. Each period shall specify an account, inclusive start/end dates and an availability percentage from 0 to 100. Periods for the same member shall not overlap. For each working day the effective availability shall be the applicable custom percentage, or 100% of the configured member/default working time if no custom period applies.
Custom availability shall be entered through a slider ranging from 0% to 100%, in increments of 5%, with the selected percentage displayed numerically. The selected percentage applies to the specified inclusive date range.

A Sprint's effective Team hours shall sum the available hours of participating Team members over that Sprint's working days; the corresponding Project-allocated hours shall apply the Team–Project allocation percentage effective on each day. The allocation share shall not create additional hours for a person participating in multiple Teams. People and Sprint summaries shall show the calculated scheduled Project hours, not claim actual timesheet consumption. Weekly work allocation rates may be expressed as hours/week or a percentage of the defined standard week and shall remain distinct from these member-availability periods.

Only the Workspace administrator may modify member availability, the default working-week basis or shared Team–Project allocations; authorized Delivery managers may inspect the resulting available capacity. Detailed holiday calendars and arbitrary partial-week work-allocation editing are not required. Story points shall remain independent of working hours, with no automatic conversion.

Outside-project reservations shall be disclosed only to the extent allowed by the corresponding aggregate/detail policies. A capacity total shall not expose a hidden project's work titles or identifiers.

## 10. Timeline

### 10.1 Purpose and visual organization

Timeline shall present a Sprint calendar across authorized projects. Beneath the breadcrumb, a compact heading area shall place the Timeline title and short purpose text on the left, with Previous period, Today, Next period and Scale controls aligned toward the upper-right. The inclusive displayed date interval and a horizontal lifecycle legend shall appear immediately above the calendar. The calendar shall have a fixed-width project-label column on the left and a wide, horizontally scrollable date grid on the right, with month/date markers across its top. Each project shall occupy a separate horizontal lane, labeled with its name and the number of intersecting Sprints. Colored Sprint bars shall span their dates within each lane and contain a short Sprint name and lifecycle state. A horizontal scrollbar shall remain available beneath the grid. The current Timeline is a calendar of complete Sprints, not a chart of individual Story/Task deadlines, dependency links or release assemblies.

The surface shall retain a compact Timeline header, calendar navigation, displayed date interval and lifecycle legend above the calendar. Project lanes shall run in parallel against the shared date axis. The legend/bar palette shall match Plan: Draft gray, Planned blue, Active amber, Completed green and Cancelled purple. Legend entries shall explain those states; they are not implemented state-filter commands.

The calendar shall discover all authorized project lanes in its interval, rather than silently restrict itself to the project currently selected for another delivery view. This Timeline does not provide a local project filter or a delivery Sprint dropdown. More projects shall append another authorized project page when available; a project with no intersecting Sprint shall retain its supported empty-lane explanation.

### 10.2 Calendar controls and navigation

| Control | Choices and result |
| --- | --- |
| Previous period / Next period | Move by one Week, Month, Quarter or Year according to the current scale, requesting that interval without changing any recorded Sprint dates. |
| Today | Show the period containing today and recenter its date line, including when the user has scrolled away within that period. |
| Scale | Week, Month, Quarter or Year; initially Quarter. Changing scale shall change the displayed interval and calendar density. |
| Sprint bar | Select that Sprint, highlight it, establish its project/Sprint/team/date context and open its inline delivery details. Selection shall not mutate the Sprint. |
| More projects | Append the next project page, with pending feedback, without changing the selected Sprint. |

A Week shall run Monday through Sunday. Month, Quarter and Year shall use their calendar boundaries. The displayed interval shall identify the inclusive start/end dates. Scrolling shall pan the loaded calendar; it shall not itself fetch a different historical interval or change Sprint dates.

The calendar shared with Plan shall provide a horizontally scrollable date grid, readable project labels/counts and a date header that remains oriented during scrolling. A today line shall appear when today lies in the interval. When opening the current period, the viewport shall center around today; another period shall remain usable from its beginning.

Bars shall be ordered chronologically within each project lane. Overlapping Sprints shall occupy separate vertical levels rather than obscure each other. A Sprint intersecting the interval shall be clipped to its visible portion while retaining its actual dates in its accessible label/hover information. Each bar shall remain a focusable selection control; Left/Right shall navigate the neighboring chronological bars in its lane. The lane's displayed count shall describe Sprints intersecting this interval, rather than all historical Sprints in the project.

### 10.3 Selected-Sprint details and delivery entry points

Selecting a bar shall open a scrollable detail region below the calendar, retaining both regions within the workspace height. The selected outline shall remain visible on the bar. Close Sprint details shall dismiss the panel without deleting work or undoing the delivery context established by selection.

The panel shall show the Sprint name, start/end dates, goal, project and authorized participating teams. Its delivery summary shall distinguish Task estimates, completed Task points, Tasks done/total and recorded completion percentage. Missing estimates/progress shall remain unavailable or unestimated; recorded Task progress shall not be labeled velocity.

The Stories section shall show each admitted Story's key/title, available narrative/description or acceptance criteria, associated Task count and its estimate/completed-point/completion summary. More Stories shall append another page where available; a failed continuation shall provide Retry Stories while retaining the displayed summary. The panel shall not silently present one page as the entire Sprint.

Open Sprint Outline and Open Board shall navigate to those perspectives with the selected Sprint's actual project, team and dates. They shall not admit work, start execution or grant edit rights. Story summaries here are inline reading content, not an alternative editable Story form; the destination views shall use the shared popup contract in §7.

### 10.4 Permissions, unavailable states and scope limits

Timeline discovery shall require a confirmed session/workspace context and the server's Sprint-calendar posture. `READ_ONLY` shall permit calendar reading; `HIDDEN` shall omit the surface. A posture failure shall show that access could not be checked with a supported Retry, and shall not be treated as permission to load everything.

Project/Sprint calendar and detail reads shall enforce `project_read` and the applicable relationship/field read decisions. Access to one project shall not reveal another project's Sprints or participating teams. Timeline shall not require Sprint creation authority merely to read an authorized calendar, and workspace administration alone shall not grant delivery visibility.

The active Timeline shall expose no drag handle, resize handle, scheduling form, dependency-authoring menu or Sprint lifecycle mutation. Sprint date editing belongs to Plan and its `sprint_create` controls. Older work-item scheduling, dependency-impact and release components/contracts shall not be treated as active Timeline capabilities.

Access assessment, calendar loading, no authorized projects and selected-detail loading/failure shall have distinct states. A calendar/detail error shall offer its supported Retry without substituting another project/Sprint. Any retained result during refresh shall remain associated with its original scope. Selecting or dismissing a bar/panel, changing scale and navigating dates shall not generate a shared work change.

## 11. Pulse delivery reporting

### 11.1 Available metrics

The metric dropdown shall offer:

- Committed vs. completed points.
- Sprint velocity.
- Burnup.
- Burndown.
- Progress burndown.
- Cycle time.
- Throughput.
- Task completion.

Blocked-work history, Workload distribution and Scope changes shall not appear as selectable metrics. Recorded scope-change evidence may still support implemented calculations, comparisons and contributor views; removing an option shall not delete its history.

### 11.2 Selection and historical coverage

A selected Sprint shall produce a report for that Sprint. An interval inherited from the workspace context shall also be applied when present. With neither a selected Sprint nor an inherited interval, the initial request shall use the current UTC date as both Start date and End date. That default shall select Sprints overlapping today and restrict their time-series samples to today; it shall not be described as automatically plotting each current Sprint's full duration.

Changing the Start/End date controls shall clear the selected-Sprint restriction and load permitted Sprints in the current project/team scope that overlap the requested interval. An All time action shall remove both the date and explicit Sprint restrictions. A Selected Sprint action shall restore the delivery-context Sprint.

A date-range request shall not remain silently pinned to the global Sprint selection. The browser shall send an empty `sprintIds` list when the period is intended to discover multiple Sprints.

Burnup, burndown, velocity and progress-burndown shall display a separate curve for each returned Sprint rather than merge unrelated Sprint baselines into one continuous curve. Long historical selections shall paginate the Sprint charts, six per page, with Newer Sprints and Older Sprints controls and a visible result count. Ordering shall use the latest recorded sample first. Explicit two-Sprint comparisons shall retain both selected charts. A responsive grid shall reduce unnecessary vertical occupation.

Choosing comparison Sprints shall clear the initial date restriction so older Sprint curves can be examined. Header dates shall select the period loaded from the server. A chart's brush and range slider shall narrow its displayed samples; they shall not be described as automatically loading older data or synchronizing every other chart's date range. Neither interaction shall modify shared delivery data.

#### 11.2.1 Selecting a reporting period

Start date and End date shall accept valid calendar dates with Start date no later than End date. Once both values form a valid range, changing either input shall request the new report immediately; this UI does not require a separate Apply button. An incomplete or invalid range shall remain an editable draft, show an error and retain the preceding valid reporting selection.

Date-range selection shall retain workspace, project, team and field-filter scope while removing explicit Sprint IDs. A Sprint shall be included when its configured interval overlaps the selected dates, subject to its started-history evidence and current access. The dates shall be inclusive UTC calendar dates; a displayed date shall not be silently interpreted as an offset from the browser's local timezone.

The header range shall be a reporting filter, not a Sprint scheduling operation. Changing it shall not edit Sprint dates, move work or recapture a baseline.

#### 11.2.2 Selected Sprint, comparison and All time

Selected Sprint shall restore the Sprint selected in the delivery context and remove the report's date restriction. Choosing two comparison Sprints shall likewise remove the date restriction and request those two Sprints. Their full available histories shall remain bounded by recorded evidence, current time and any active historical cutoff.

All time shall remove both explicit Sprint selection and the header date range. It shall retain project/team scope, field filters and any active As of selection. It shall request all permitted started Sprints within that scope; it shall not mean every workspace, inaccessible project or future planned Sprint.

Blank header dates shall not alone identify All time: a selected-Sprint or two-Sprint comparison may also have no date restriction. The active Sprint selection and the date range together shall define the requested scope.

#### 11.2.3 Different metrics use the period differently

| Presentation | Effect of the selected date range |
| --- | --- |
| Committed vs. completed points | The range discovers overlapping Sprints. Original commitment remains each Sprint's frozen baseline total and is not prorated to the selected days. The completed series uses the last returned velocity sample when available within the reporting selection. |
| Burnup, burndown, progress burndown and Sprint velocity | The report reconstructs the supported state from its recorded evidence and returns samples within the selected dates and applicable Sprint/cutoff bounds. A later start date shall not reset cumulative delivery to zero. |
| Throughput | Qualifying completion times shall fall within the intersection of the reporting period, Sprint interval and applicable reporting cutoff. Daily and weekly grouping organize those results; they do not move the header dates or fetch an additional reporting period. |
| Cycle time | The period selects qualifying completed Tasks. Their recorded elapsed duration may begin before the selected period; the beginning of the filter shall not replace the Task's first recorded active entry. |
| Task completion | The report scope determines which Sprints are read, but their percentage values come from the current authorized delivery read. The end date is not a historical snapshot date for this chart. |
| Recorded scope events in comparisons | The existing comparison uses the selected Sprints' authorized recorded changes through the applicable cutoff. The header interval does not independently prorate a baseline or turn those event counts into point changes. |

When the requested interval lies outside the available observation period, a historical curve shall show the supported empty/unavailable state. The application shall not extend the last value indefinitely, invent future samples or manufacture a baseline to fill the range.

#### 11.2.4 Zoom and chart pagination

A brush or range slider shall change the visible portion of that chart's already returned samples. It shall not expand the server query to earlier Sprints. To load an earlier period, the user shall change the header dates, choose comparison Sprints, or select All time.

Newer Sprints and Older Sprints shall page through Sprint charts already included in the report selection. Those controls shall not change the reporting interval, imply that another six Sprints have been fetched from the server, or replace the selected dates with a different period.

#### 11.2.5 Historical cutoff and return to live

As of shall reconstruct supported reporting evidence no later than the selected UTC time or recorded event. It shall retain the report's selected projects, Sprints and interval. For a time-series sample to be shown, it shall satisfy both the reporting range and the historical cutoff.

Return to live report shall remove the As of cutoff while retaining the current reporting selection. All time shall not itself perform this return to live. Task completion shall remain explicitly unavailable while an As of report is active.

An unsupported historical field filter shall disable or reject the historical action rather than silently substitute current field values for past state.

#### 11.2.6 Context and stale results

Changing dates, Sprint selection or historical cutoff shall establish a new report query and invalidate incompatible contributor/export decisions. A response for an earlier selection shall not replace the report for a newer selection merely because it arrived later.

The report owner shall establish its initial period from the current workspace context when that binding changes. The UI shall not promise that an independently edited Pulse period is a permanent global Sprint/date preference or will survive every route/context change.

### 11.3 Metric meanings

| Metric | Meaning |
| --- | --- |
| Original commitment | Task points recorded in the frozen Sprint baseline, within the authorized reporting scope. The Committed vs. completed points view pairs these with the latest returned velocity sample for each Sprint when that sample is available. |
| Burnup | Completed in-scope Task points at the recorded time, with a separate total-scope line where that evidence is available. |
| Burndown | Number of incomplete in-scope Tasks. Partial completion and points do not change this Task count. |
| Progress burndown | 100 minus the average completion percentage of in-scope Tasks. Tasks contribute equally rather than being weighted by points. |
| Sprint velocity | A cumulative points-over-time curve for each Sprint, using qualifying recorded Task completions and the reporting cutoff's completion/reopening evidence. It is not an average of several Sprints and is not weighted by partial completion percentages. |
| Throughput | Distinct qualifying completed Tasks, with supported daily, weekly and Sprint views. |
| Cycle time | Calendar elapsed days from the first recorded active-state entry to the latest qualifying completion. Completed Tasks with adequate evidence contribute average, median and nearest-rank 85th-percentile values. Blocked periods and elapsed time between reopened completions remain part of elapsed time; unfinished Tasks are excluded. |
| Task completion | The arithmetic mean of current recorded Task completion percentages for each selected Sprint. Each Task contributes equally; completed Tasks contribute 100%. The view also shows completed-Task count versus total Task count. It requires a selected project and at least one reported Sprint and is unavailable in an As of report. |

Parent roll-ups shall not be counted again as independent completed delivery work. Membership additions, removals, estimate changes and reopening shall be interpreted through recorded events rather than silently rewriting the original baseline.

Team-filtered original commitment shall remain unavailable when the frozen evidence does not establish a reproducible team attribution. A Sprint-wide commitment shall not be relabelled as a complete team commitment.

### 11.4 Chart presentation and interaction

**Committed vs. completed points.** The view shall use bars and a corresponding value table grouped by Sprint. Committed and completed point values shall retain distinct series. Selecting a permitted commitment bar or its table action shall open the authorized contributing work. An unavailable completed value shall be omitted or identified as unavailable, not plotted as zero.

**Burnup, burndown, Sprint velocity and progress burndown.** Each Sprint shall have a step curve against recorded UTC timestamps. Burnup shall include the available dashed total-scope line; the other series shall use their metric's defined units. Burndown shall use whole Task counts, and progress burndown shall use a 0–100% axis. Date labels and hover values shall identify recorded time. Curves shall not join across missing values to imply unrecorded history.

Curve samples shall begin with the recorded Sprint baseline and include the supported work/Sprint event instants and daily boundaries. Reconstruction shall stop at the applicable current time, Sprint end or recorded completion, and historical cutoff. A requested date interval shall restrict the returned samples within those bounds; extending a range shall not fabricate observations before the baseline or future delivery after the reporting cutoff.

The curve's brush and accessible range slider shall let the user inspect a smaller visible portion of the already loaded history. Selecting a point shall identify its recorded time and value. Expand details shall open the curve's side panel, with mutually selectable Recorded values and contributing-work tabs. Recorded values shall be selectable through buttons as well as chart interaction.

Contributing-work labels shall match the selected metric: incomplete Tasks for burndown, the in-scope Task set for progress burndown, and completed work for burnup/velocity. The supported point selection shall constrain the relevant contributor view; velocity work shall use recorded qualifying completion times for that point. Opening a contributing Task shall retain its canonical identity.

The View selected historical time action shall request a server-side As of report when available. Simply selecting a plotted point shall not silently replace the entire live report with a historical report.

**Throughput.** The view shall provide Daily, Weekly and Sprint grouping controls, a bar chart, a recorded-values table and the supported brush/range slider. A selected daily or weekly bucket shall retain that bucket's reporting interval when opening contributors. Missing or incomplete buckets shall remain distinguishable from a confirmed count of zero.

**Cycle time.** The view shall present average, median and 85th-percentile calendar-day bars per Sprint, with the corresponding numeric table and contributor actions. An incomplete-evidence warning shall identify statistics based on a recorded subset. A known completion without a recorded active-state entry shall not supply an invented cycle duration.

**Task completion.** This chart shall use the authorized delivery-work read for the reported Sprints, rather than reuse the historical progress-burndown samples. It shall show current percentage bars on a 0–100% axis and a table of completed/total Tasks and average percentage. Selecting a Sprint shall expose its contributing Tasks and their recorded percentages. Historical completion percentages shall not be inferred from points or reconstructed by this chart. Selecting an older Sprint in a live report does not turn these current values into a snapshot of that Sprint's past completion state.

### 11.5 Comparison, evidence and export

Compare sprints shall let the user choose two authorized started Sprints. The available comparison table shall include committed and completed points, recorded addition/removal/estimate-change counts, throughput, and cycle-time average/median/85th percentile. Scope event counts shall remain counts of events, not be described as changes in point totals. The existing Workload comparison row is unavailable and shall not be represented as a working workload-distribution calculation.

Differences shall require available values for both Sprints and shall use the second selected Sprint minus the first. A signed difference shall not by itself be labelled an improvement or deterioration. Changing comparison or reporting scope shall invalidate stale contributor and export selections.

Historical curves shall use available frozen membership, Sprint changes and work activity. Missing baseline, workflow or percentage evidence shall produce a gap or unavailable result rather than fabricated zeroes. Demonstration-generated history shall remain distinguishable where the reporting projection identifies it.

Authorized users shall be able to inspect contributing work and recorded values, select the supported historical event/time context, compare two Sprints and open related work from the report. Historical context shall be selectable through the available recorded-event control or a valid UTC date/time, visibly labelled, and reversible through Return to live report. As of is a cutoff within the chosen reporting scope; it does not itself expand the selected Sprints or date range.

Current authorization shall also constrain historical disclosures. Historical field filters that cannot be reconstructed from recorded evidence shall be rejected rather than evaluated against misleading current values.

Report export shall require `report_export` independently of report viewing. Its data shall correspond to the confirmed selection and authorized evidence. The implemented report artifact is `delivery-report.json`, containing the supported report dataset rather than a chart image, PDF or CSV rendering. Audit CSV is a separate administrative export. The Export control and its pending/unavailable/result message shall remain together above the report.

The report reader shall reuse current authorization facts within one read-only transaction and avoid unrelated project work where a project is selected. A broad All time selection may still involve substantial history; the default page shall not request the entire workspace history merely to draw the current Sprint view.

## 12. Security model

### 12.1 Model and trust boundary

Jext shall use a hybrid of Role-Based Access Control (RBAC), Relationship-Based Access Control (ReBAC) and Attribute-Based Access Control (ABAC).

| Model element | Meaning in Jext | Example |
| --- | --- | --- |
| RBAC — role capabilities | The user's single workspace role supplies the applicable operation capabilities through scoped role definitions/bindings. | A role may carry `sprint_plan` without `sprint_start`. |
| ReBAC — required relationships | Membership, ownership and associations establish which workspace, product, project, team or Task the user may operate on. | A Contributor must belong to a team associated with a project; a Product owner must be assigned to a product to manage its backlog. |
| ABAC — contextual restrictions | Decisions apply requested fields, resource/operation attributes and policy restrictions. Revision checks additionally protect a mutation from stale input. | A Contributor may transition an owned Task in an open Sprint while its title remains read only. |

These elements shall combine rather than operate as alternative ways around one another. For a role-governed operation, a matching capability shall remain subject to its scope, required relationships, explicit denials and business/state restrictions. Default-denied access shall not become allowed because an account's displayed role sounds sufficiently senior.

The server shall be authoritative. Browser navigation, hidden controls, cached posture labels and client-supplied identifiers shall not constitute permission grants.

Authentication shall establish who is requesting an operation. Authorization shall establish what that confirmed requester may do to the specified resource now. Signing in successfully shall not establish project participation, product ownership or permission to use every perspective.

The architecture shall separate a central policy decision point, request/controller enforcement points, persisted authorization facts and administrative configuration.

### 12.2 One role per workspace

A user shall have at most one effective role across a workspace, including grants obtained through supported security-group bindings. A user shall not accumulate a Product owner role in one project and a Contributor role in another project within the same workspace.

Multiple bindings of the same role shall not be interpreted as multiple independent roles. A direct assignment and an inherited group assignment shall not introduce different roles for the same user. The supported assignment flow shall reject such a conflict, and database constraints/triggers shall protect that invariant for persisted bindings/group changes. Conflicting effective role facts encountered during evaluation shall produce an unavailable decision requiring administrative correction, rather than combining both roles' capabilities.

Role definitions shall be configurable bundles of capabilities. Account-role assignments, Team memberships, Project–Team associations and Product ownership shall be persisted separately. Project participation shall be derived from the active Team membership and Project–Team association. Changing one shall not silently rewrite the others.

Recognized business responsibilities include Workspace administrator, Project administrator, Product owner, Delivery manager, Contributor, Team lead and Viewer. A username, persona label or visible menu title shall not grant one of those responsibilities.

Action capabilities and the implemented business-role restrictions shall both apply. Giving a custom role a capability shall not automatically remove a rule that reserves a sensitive field or workflow to a recognized responsibility.

Recognized responsibilities shall use their stable role identities and the server's role mapping. Renaming a custom role to Product owner or Delivery manager shall not make it that recognized responsibility. UI labels, usernames and profile changes shall not change role identity.

An active member without a relevant role grant shall not obtain role-governed operations. Their supported own-account operations may remain available under their separate ownership rule; that exception shall not grant work-content access.

#### 12.2.1 Default roles and assigned permissions

These default capability assignments are the configured starting permissions. **Read** below abbreviates `project_read`, `item_read`, `historical_read`, `report_read` and `attachment_read`; it is documentation shorthand, not an additional capability.

| Default role | Assigned capabilities |
| --- | --- |
| Workspace administrator | `workspace_administration`, which expands to the server's administrative capabilities without granting delivery reading/execution. |
| Project administrator | Read + `administration_access`, project_configure, project_roles_manage, `security_configure`, `security_inspect`, `security_simulate`, `sprint_plan`, `audit_read`, `audit_export`. |
| Product owner | Read + `item_create`, `item_edit`, `item_rank`, `item_assign`, `comment`, `sprint_plan`, `report_export`. |
| Delivery manager | Read + `item_create`, `item_edit`, `item_rank`, `item_assign`, `item_transition`, `comment`, `sprint_plan`, `sprint_create`, `sprint_start`, `sprint_complete`, `capacity_read`, `report_export`. |
| Contributor | Read + `item_assign`, `item_transition`, `comment`. |
| Team lead | Read + `comment`, `capacity_read`. |
| Viewer | Read. |

Administration may change these persisted capability bundles. The table lists assignments, not unconditional effective access: product ownership, project/team relationships, policies, field permissions and workflow restrictions still apply. In particular, a Product owner's `item_assign` grant shall not enable Task ownership editing, and a Contributor's edit/transition grants shall retain the restrictions in §6.4. `item_transition` shall cover authorized Task workflow, percentage and completion actions; `item_edit` shall be required for Task content editing. Comment grants are further restricted to assigned Tasks and Tasks in Review except for Delivery managers on managed Tasks (§6.4). Catalog entries such as `attachment_read` shall not imply completion of the disabled attachment journey.

### 12.3 Workspace administration and delivery participation

Workspace administration shall manage workspace configuration, accounts and the authorized administrative resources. It shall not automatically grant the `project_read` and delivery-action capabilities needed to use delivery perspectives.

Project participation shall be determined by active membership in the Project's single associated Team. An account belonging to that Team shall participate in the Project without requiring an additional account–Project membership, Project access grant or Project-scoped role binding.

Participation shall establish the Project's shared delivery audience. Reading and acting on its resources shall still require the applicable workspace role capabilities, field/action restrictions and policies. Membership in another Team, Product ownership, Task assignment or a security-group role binding shall not independently establish Project participation.

Workspace administration shall not automatically confer Team membership or delivery-reading capabilities.

Team membership and team-to-project association shall be distinct facts. Belonging to a team with no association to the requested project shall not suffice; belonging to the Project's associated Team shall establish Project participation but shall not supply missing role capabilities. A security group shall not count as a delivery team merely because it carries a role binding.

The `workspace_administration` capability shall govern workspace-wide Product–Project links, Team–Project associations and allocation shares, default working-week configuration and member availability. These mutations shall be reserved to recognized Workspace administrators; Delivery managers, Product owners and Project administrators shall not acquire them through routine delivery/project capabilities. Project-specific task execution remains separate from workspace management.

Outline, Board, Timeline and Pulse discovery shall require `project_read` in the relevant delivery context. Further actions shall require their own capabilities and policy checks. People shall additionally use its capacity/team posture.

Removing a required team membership or project association shall affect subsequent authorization even when the account retains its role or a Task assignment. A saved navigation preference, open popup or known Sprint identifier shall not preserve access after the relationship is lost.

A Project administrator's scoped administration shall not imply workspace-wide administration. A Team lead's team/capacity responsibility shall not automatically supply project delivery access. Neither responsibility shall be treated as an implicit union with a second workspace role.

### 12.4 Product Backlog boundary

Product owners shall be associated with the products they own. Product Backlog access shall require the recognized Product owner role and an effective ownership association to the requested active product. Product Backlog access shall be determined at that product boundary and reflected through the server's product posture.

The current workspace/product ownership entry path shall return `FULL_ACCESS` for an eligible owner and `HIDDEN` when that ownership admission is denied; unavailable facts shall remain unavailable. The presence of a `READ_ONLY` label in other scoped projections shall not be represented as an already provisioned general read-only Product Backlog sharing feature.

Product ownership shall not grant routine delivery access to every recipient project. Conversely, project participation shall not make a user the owner of an unrelated product.

Product descendants shall retain the authorization meaning of the approved product scope. Delivery reads shall retain the authorization meaning of the approved project/Sprint scope.

Once an owned product's hierarchy is admitted for reading, its Initiatives, Epics and Stories shall not be subdivided by legacy per-item audiences. Their parent/product identities and recipient-project relationships shall still be validated. Opening a descendant by identifier shall not allow a caller to cross into another product.

Product ownership shall establish the product-level read/management boundary, without enabling every delivery field or command. A Task's execution controls, a Story's project transfer, Sprint proposal/admission and recipient choices shall retain their applicable operation, field and destination checks. Removing product ownership or the recognized role shall remove that ownership-based access on subsequent evaluation.

### 12.5 Action, field and relationship checks

Capabilities shall describe operations such as `project_read`, `item_edit`, `item_assign`, `item_transition`, `comment`, `sprint_plan`, `capacity_manage`, `report_read` and `audit_export`.

A decision shall consider the authenticated requester, the principal being evaluated, the resource scope, the action and any relevant field or relationship. Policies may explicitly deny capabilities, fields or relationships. A positive role grant shall not override an applicable denial or domain restriction.

#### 12.5.1 Scope and decision inputs

Role definitions and role bindings shall each constrain their applicable resource scope. Both shall have to contain the requested scope: a workspace grant may apply within that workspace, while a project/team/item-specific grant shall not silently apply to a sibling resource. A submitted workspace, project, team or item identifier shall be validated as a real, coherent resource relationship rather than trusted as an authorization claim.

| Decision input | Required meaning |
| --- | --- |
| Requester and session | The authenticated account making this request, with current active session/workspace membership. |
| Principal | The account/group whose access is being evaluated. For an ordinary work operation this is the requester; evaluating someone else requires authorized security inspection. |
| Resource scope | The actual workspace and applicable project/team/item boundaries. Product routes additionally resolve and validate product ownership/parentage. |
| Action | The canonical operation capability, such as `item_transition` or `sprint_start`; a readable object does not imply all its actions. |
| Field or relationship | The specific value/link being read or changed, including applicable policy denials. A general edit grant does not enable all fields. |
| Current facts | Effective role/bindings, membership and ownership facts, resource attributes and policies; a submitted change also carries the relevant revision/operation identity. |

An applicable `denyCapabilities`, `denyFields` or `denyRelationships` restriction shall constrain the corresponding decision. Policies shall not provide an unreviewed alternative grant around required product ownership, project participation, business-role restrictions or Sprint/workflow constraints. A capability in the server catalog shall not make an otherwise unavailable route or UI journey an implemented feature.

#### 12.5.2 Decisions and presentation postures

| Core decision | Meaning and required treatment |
| --- | --- |
| Allowed | The requested operation is permitted for these identities, scope, action and field under the evaluated facts. It is not a reusable grant for a different operation or later write. |
| Denied | The operation fails its grant, relationship, scope, policy or business restrictions. The caller shall not perform it. |
| Unavailable | Required facts/context could not be established, or the decision is malformed/unusable. The caller shall fail closed and show its supported unavailable/retry state instead of assuming permission. |

The browser-facing posture shall summarize a particular surface/control, not replace the core decision. `HIDDEN` shall omit the relevant surface, `READ_ONLY` shall permit its approved reading and `FULL_ACCESS` shall enable only the actions represented by that specific projection. A Plan posture of `READ_ONLY` shall still allow separately authorized planning/lifecycle commands; it describes discovery rather than a blanket prohibition of all edits.

Postures and action projections shall remain tied to the current actor, session, workspace and relevant resource context. A generic label from one screen shall not enable an unrelated control elsewhere. Unavailable/pending posture shall not be interpreted as `FULL_ACCESS`, and a denial explanation shall not disclose restricted work.

#### 12.5.3 Field, action and recipient independence

Read, content editing, Task execution, reassignment, comments, planning, lifecycle and exports shall remain separate decisions. The shared popup requirements in §7.1 shall apply at every entry point, including menus and Board dragging. A disabled or omitted field shall not be submitted as an incidental side effect of saving another field.

Task ownership, open-Sprint membership and Review state shall be used for their documented execution and comment rules. Contributors and Product owners may comment only on assigned Tasks or accessible Tasks in Review; Delivery managers may comment on all accessible managed Tasks. Stories shall not have comments. These restrictions shall not turn assignment into a separate Task visibility audience.

The Task responsibilities in §6.4 shall be enforced in addition to role capability grants. For example, a Product owner may edit permitted Task content while its execution controls remain read only; a Contributor may execute an owned open-Sprint Task without editing its content or estimates. The Contributor reassignment path shall require its mandatory reason and eligible recipient checks, rather than enabling unrestricted ownership editing.

An operation involving another resource/person shall validate that destination too. Moving work shall preserve valid product/project parentage, admitting a Story shall validate its Sprint context, and assignment/handoff shall use eligible project/Sprint recipients. Knowing a target identifier shall not satisfy these checks.

### 12.6 Delivery item visibility

The supported delivery model shall not let users independently restrict the audience of an Epic, Story or Task. Team members with project/Sprint read access shall see the shared admitted work.

For admitted Sprint collections, the project/Sprint boundary shall establish the shared work audience. Readers shall not rediscover a separate Task audience or traverse ancestry to invent additional visibility decisions for each card. Structural checks shall still establish that returned work belongs to the requested workspace/project/Sprint, and required field/action projections shall retain their own meaning.

Item Visibility shall not be an Administration tab or an editable field on the current product/delivery forms. Older visibility tables and security contracts shall not be presented as the active delivery permission model.

Checks shall still protect object identity, valid scope and relationships. A known item identifier shall not grant access to another workspace, product or project.

Assignment shall choose who may execute work or receive attention, not who may see teammates' admitted work. A Contributor's inability to drag another person's Task shall therefore leave that Task readable. Proposed product work shall use the applicable product/planning/project boundary; being unassigned shall not create an extra visibility audience.

### 12.7 Authentication and sessions

Authentication shall use email and password with modern password hashing. The implemented hash format is Argon2id. Credential attempts shall be subject to the supported durable rate limits.

An active account, valid stored session and active workspace membership shall be required for workspace operations. The browser session shall use a Secure, HttpOnly, SameSite cookie. Protected mutations shall require the configured CSRF evidence. Credential sign-in shall require HTTPS and a valid request origin.

The request's workspace header/path/query shall select a requested context only. Conflicting or malformed workspace context shall be rejected; the server shall confirm membership using the stored session. Browser actor identifiers, role labels and authorization-scope query strings shall not authenticate a different account or supply capabilities. CSRF evidence shall protect the session-bound mutation path without replacing authorization.

Policy-required TOTP shall be supported when the required account secret is configured. Passkeys and enterprise SSO are not implemented authentication options in this baseline.

Account deactivation, session expiry, logout and authorized session revocation shall prevent further protected use. A stale browser identity shall not keep a revoked account authorized.

Invitations and password recovery shall use the implemented expiring, single-use challenge flows. Sending their links requires configured signing/origin settings and an operational SMTP relay; the public demo shortcut buttons shall use ordinary authentication rather than an authentication bypass.

Session/account revocation shall take effect on subsequent protected requests and supported live delivery checks. Browser cleanup shall follow confirmed access loss; an unavailable check shall not be presented as a successful logout or as proof that a pending shared mutation failed.

### 12.8 Enforcement in code

The system shall confirm identity and session facts and bind the authenticated request to protected routes and produce scoped decisions using current facts from the access-policy and membership repositories.

| Enforcement stage | Required responsibility |
| --- | --- |
| Protected request admission | Resolve the workspace, confirm the stored session/account/membership and require CSRF evidence for protected mutations. |
| Surface/collection disclosure | Evaluate the applicable product, project, planning, capacity, report or administrative boundary before returning its permitted records/fields. |
| Control/action projection | Return the supported editable fields, eligible recipients, posture or drag destinations for this context without granting unrelated operations. |
| Mutation transaction | Reconfirm current identity/authority, affected resources/targets, allowed changes, business state and revisions before applying effects. |
| Persistence and settlement | Commit the authorized effect together with its required audit/outcome/invalidation records; rollback shall not leave a falsely confirmed partial change. |
| Browser reconciliation | Use the confirmed response to refresh matching representations; keep denied, stale and uncertain outcomes distinct and use their supported recovery paths. |

Controllers shall enforce the required boundary for their surface and validate mutations within their transaction. Repositories shall persist validated effects; they shall not treat arbitrary browser state as authority.

Read-only authorization snapshots may reuse facts within the same database transaction. They shall not be carried across writes or used as permanent authorization caches. A previously displayed action or drag destination shall not guarantee permission at commit time.

Boundary-level reuse shall preserve the agreed work model: authorized product descendants and admitted Sprint work shall not acquire independent audiences merely because their fields/actions are projected. Browser query caching may reduce repeated discovery but shall never make a stale permission authoritative for an API write. No security configuration shall require rebuilding the frontend to persist or enforce a changed server role/policy.

Security-sensitive mutations shall record their corresponding audit event and outcome through the supported transaction. Review and mutation revisions shall prevent applying a stale security proposal against a different effective basis.

### 12.9 Disclosure boundaries

Search, choices, collections, comments, attention, reports, exports and live cues shall disclose only their authorized scope. Administrative inspection of another principal shall require its own inspection permission; it is not unrestricted impersonation.

Unauthorized work shall not be made discoverable through drag targets, report contributors, attachment metadata or event payloads. Unavailable data shall not be shown as a complete global count or an invented zero.

Workspace subscription admission shall not grant workspace content. Each supported live cue shall retain its recipient/current-access checks. A saved view, copied reference, personal preference or notification shall not grant access to its referenced work.

Historical reports and exports shall remain subject to current disclosure authority. Selecting an older date or a previously readable Sprint shall not bypass revoked project access. `report_export` and `audit_export` shall remain independent from their respective read capabilities, and attachment metadata/read authority shall not enable disabled uploads.

When established access loss removes reading, the browser shall clear the affected protected representations through its supported reconciliation. When only edit authority is lost, readable content may remain while its action controls become unavailable. A temporary read/posture failure shall show an unavailable state without claiming that access has been permanently revoked.

### 12.10 Security configuration and persistence

The Administration workflows in §13 shall configure durable role definitions and capabilities, account-role bindings, Team memberships, Project–Team associations, Product ownership and supported policy settings. Project participation shall be derived from Team membership and the Project's associated Team, not from separate account–Project grants. Changing role capabilities shall not silently change Team membership, and assigning Product ownership shall not create Project participation.

| Administrative change | Required constraints and outcome |
| --- | --- |
| Create/update/delete a role | Require configuration authority for the scope and the applicable review/revision checks. Persist the capability definition; reject deleting a role with existing account/group bindings. |
| Associate an account with a role | Require the workspace administration flow and reviewed current basis. Replace its supported direct role assignment while preserving one effective workspace role; reject an inherited conflicting group role. The supported account-role change shall retain at least one active workspace administrator. |
| Change a scoped role binding | Require the applicable role-management capability and current review. The binding may constrain capabilities within its scope but shall not establish Project participation independently of Team membership. |
| Change a team membership/project association | Require `workspace_administration` for Team–Project links and their percentage allocations; preserve exactly one associated Team for each Project and invalidate affected authorization projections. Team membership administration shall follow its separately authorized workspace controls. |
| Associate a Product owner with a product | Require workspace administration authority and an active workspace member with the recognized Product owner role. Persist ownership separately from role and project/team membership. |
| Set default working week or member availability | Require `workspace_administration`; reject overlapping custom availability intervals for the same person. Persist and recalculate relevant capacity projections. |
| Associate a Project with a Product | Require `workspace_administration`; preserve exactly one Product per Project and its single Team association. |
| Change security policy | Require scoped configuration authority and its review. A project-level configuration path shall obey the workspace policy that permits such delegation. Persist restrictions/settings without granting unrelated capabilities. |

A review shall identify the intended change and its current authorization basis; opening or cancelling it shall not mutate the configuration. Confirmation shall revalidate the requester, intent, basis/revisions and required capability. Stale/denied reviews shall not authorize a write. Successful changes shall persist across page reloads and backend restarts, with the required audit/outcome record; uncertainty shall use the supported outcome recovery instead of claiming success.

Explicit denials and business constraints shall remain visible as restrictions in supported impact/effective-access inspection. Adding a capability shall not be reported as unconditional access when team/product/ownership/state conditions are still absent. The server and persisted records shall determine the result, rather than an administration checkbox or cached preview alone.

Ordinary reloads and service restarts shall not reset role, permission, Team association or availability edits.

### 12.11 Perspective and action security association

Navigation shall use the same server security foundation as the corresponding route. Entering a perspective shall authorize discovery of its permitted scope; every additional command shall retain the independent operation requirements below.

| Surface/control family | Discovery/read boundary | Independent action constraints |
| --- | --- | --- |
| Product Backlog | Recognized Product owner plus ownership of the selected active product and its product posture. | Applicable product management, field, parent/horizon and delivery-handoff rules; no implicit Task execution rights. |
| For You | Authorized project/Sprint participation and current relevance to the user. | Task execution, blocker, comment/review and handoff controls use the same rules as their shared popup elsewhere. |
| Outline / Board | `project_read` with the project/team access path; selected Sprint work remains shared among its authorized readers. | Outline admission requires `sprint_plan`; Task creation/editing/assignment/transitions use their respective capabilities and role/ownership/state conditions. Board drag destinations must match current work/workflow revisions. |
| Plan | Recognized Product owner, Delivery manager or Project administrator, project participation and `project_read` plus `sprint_plan`. | Proposals/admission retain `sprint_plan`; Sprint record/date edits and Mark Planned require `sprint_create`, Start requires `sprint_start`, and Complete/Cancel require `sprint_complete`. |
| Timeline | Server Sprint-calendar posture based on authorized `project_read`. | Current surface is read only; selection/navigation grants no date or lifecycle mutation. |
| People | Applicable project/team and `capacity_read` posture. | Workspace administration is required for member availability and shared allocation changes; reading a team or managing a delivery Sprint is not an allocation-write grant. |
| Pulse | Authorized delivery scope with the applicable report-read decisions. | Historical evidence/current field disclosure remain constrained; export additionally requires `report_export`. |
| Administration | `administration_access` or its supported administrative-capability admission path. | Each section/command requires its own account, product, project, team, role/policy, inspection or audit authority; entry does not grant all sections or work-content access. |
| Account and personal preferences | Confirmed identity and the supported own-account ownership rule. | Target must be the current account/personal context; inspecting or revoking someone else's sessions requires separate administrative authority. |

The shared popup and menu requirements in §7 shall make these associations visible at control level. No page, popup, action menu or drag gesture shall act as an alternative authorization system. Adding a hidden navigation item or enabling a control through browser tools shall not make its protected server operation succeed.

### 12.12 Required security outcomes

The model shall produce these representative results; they explain combinations of rules rather than assign additional default grants to any role:

- A Contributor who retains their role but leaves the Project's associated Team shall lose that Project's delivery access on subsequent evaluation.
- A Product owner assigned to a product may read its approved product hierarchy, while delivery views for a recipient project still require that project's access path and capabilities.
- Authorized teammates shall read the same admitted Sprint Tasks; only eligible actors/owners shall receive execution and drag controls.
- A planner with `sprint_plan` but without `sprint_create` shall propose/remove eligible Stories while Sprint name/goal/date editing remains unavailable.
- A Workspace administrator with only administrative capabilities shall administer the workspace without gaining ordinary Board, Outline, Timeline or Pulse delivery access.
- An applicable policy denial shall constrain a positive capability grant, and incomplete/conflicting authorization facts shall never be promoted into permission.
- A role or membership changed after a popup/review was opened shall be checked again by the protected write, even if the browser still shows an older enabled control.

Acceptance shall include direct protected API attempts as well as visible UI behavior. Hiding the entry point alone shall not count as security enforcement.

## 13. Administration and account management

### 13.1 Accounts and profile

Administration shall provide the implemented account discovery, invitation, deactivation, session and account-role assignment workflows, subject to workspace authority.

Each account shall have a username and email identity. The Account surface shall let a user edit their own username, change their password, inspect their sessions and perform the permitted revocation/logout actions. The current profile form exposes a read-only email and an editable username; separate first-name/last-name editing is not part of this profile.

Usernames shall follow the supported uniqueness and format rules. Changing the displayed username shall not replace the stable account identifier used by assignments, comments, memberships and audit records.

### 13.2 Products, projects and teams

Products shall support creation, update, archiving and Product owner association. Project creation shall require a Project name, Project key, Product and Team. Product and Team shall be selected from existing records in the same workspace. The Workspace administrator shall establish both associations when creating the Project. A Project shall not be created without exactly one associated Team. Every created Project shall have one valid Product relationship and exactly one associated Team upon creation.

Team administration shall support team creation, membership and Project association. Exactly one Team shall be associated with each Project, while a Team may serve many Projects. The Workspace administrator alone shall create/change these associations, set the Project share of each Team's working time (0–100%) and associate Projects with Products. The effective allocation shares across a Team's Projects shall total 100%; These shares shall be distinct from Task ownership and member availability. Association with a Project shall not be inferred merely from having participated in a Sprint.

The Administration → Projects list shall display each Project's name, associated Product and associated Team. Authorized Workspace administrators shall be able to change the Project's associated Team through a dedicated Change team action. The operation shall replace the existing Team association, never add a second Team. A Team may remain associated with multiple Projects. Changing the associated Team shall change which Team's members participate in the Project, subject to role capabilities and policies. Administration → Projects shall not expose Manage access, and Administration shall not provide a standalone Project access page. Team membership shall be managed through Administration → Teams. Redundant project dropdowns shall not appear above a list already displaying all the relevant project records.

Workspace administration shall also provide the default working-week setting and an editor for each member's dated availability-percentage overrides. It shall reject overlapping periods for the same person and expose the resulting scheduled allocation hours to authorized People and Sprint views, without enabling a separate holiday calendar. In Administration → Accounts, selecting a workspace member shall provide an Availability editor. The editor shall offer inclusive Start date and End date fields, an availability slider from 0% to 100% in 5% increments with its current numeric value displayed, and Save/Cancel controls. Saved periods shall appear in that member's availability list, with authorized editing and deletion. Overlapping periods for the same member shall be rejected.

### 13.3 Roles, policies and access inspection

Roles and policies shall provide explicit role selection, capability selection and reviewed persistence. Creating a role shall require Create a new role to be selected, a valid entered name and at least one selected capability. Editing a role shall offer the corresponding update action.

Role deletion shall require the applicable role-management authority and the current revision. A role still assigned to an account or group shall not be deleted until those assignments are resolved.

Account-to-role association shall be available in the administration UI and shall preserve the one-role-per-workspace rule. The supported impact review shall show relevant added, removed, unchanged and still-restricted access rather than represent every new role capability as unconditional access.

Effective-access inspection shall evaluate an authorized principal, resource and action and show the supported origins/restrictions. Policy simulation shall not grant temporary access or expose protected resource content.

The Role permissions panel shall show each role and its assigned permission labels. Each label shall have a stable identifier, readable name, plain-language description of authorized actions and relevant business-role, ownership and workflow restrictions. Authorized administrators shall configure labels per role through reviewed persistence; the server shall apply the result without a frontend code edit. `workspace_administration` shall cover workspace-wide account, Product–Project, Team–Project allocation and member-availability management, but shall not grant delivery reading/execution. Task controls shall require both the corresponding permission label and the responsibility rules in §6.4; a checked label alone shall not bypass those rules.

### 13.4 Audit

Audit history shall be a dense chronological record with one event per line. Selected-event detail and Export audit CSV shall remain available at the bottom of the audit area. Filtering and export shall require their corresponding authority.

Audit entries shall retain the supported actor, action, resource, scope, timestamp, result, changed values and reason. Passwords, raw session tokens and deployment credentials shall not be written into audit payloads or diagnostic output.

## 14. Persistence, collaboration and failure handling

### 14.1 Runtime and storage

The supported backend shall use SQLite 3.51.3 or newer with the required JSON and constraint support, on persistent local storage. Deployment shall use one application instance and one Uvicorn worker for the configured database.

Initialization and schema upgrades shall be explicit. Normal startup shall verify the existing database and current migration state rather than silently create or upgrade it. Applied migration files shall retain the contents required by their recorded checksums.

Transactions shall preserve hierarchy, membership, role, revision and accounting integrity. A domain mutation shall not confirm success while its required accompanying records have failed to persist.

### 14.2 Concurrent operations

Browser operations shall distinguish pending, confirmed, failed and uncertain results. Revision conflicts shall prompt refresh/reconciliation. Unsupported automatic merging shall not be promised.

Operations using stable identifiers and stored outcomes shall retain their supported retry semantics. Reusing an operation identifier for a different intent shall be rejected where that contract applies.

Security and Sprint lifecycle changes shall wait for authoritative confirmation. A network interruption shall not convert an uncertain result into a confirmed mutation.

### 14.3 Live updates

The implemented live transport is a server-sent event stream backed by a persisted invalidation outbox. Live messages shall identify authorized invalidations and cause the relevant client reads to refresh; they are not an unrestricted broadcast of domain records.

Identity and disclosure checks shall apply at subscription and delivery. Revoked or unhealthy protected delivery shall close the affected stream and use the supported recovery path.

Product branch updates shall target the affected branch where the cue allows it. Broader non-disclosing recovery may refresh more data. A normal work change shall not require indiscriminate reloading of every security and navigation query.

Collaborative presence cursors and a complete real-time conflict-merge editor are not part of this baseline.

### 14.4 Errors and accessibility

Denied, stale, unavailable and invalid operations shall have distinguishable supported outcomes. The UI shall retain enough form and context information for its provided retry/cancel flows, without claiming universal offline draft recovery.

Supported forms, menus, buttons and drag alternatives shall remain keyboard accessible. Color signals shall be accompanied by text, borders, tags or other visible meaning. Reduced-motion preferences shall be respected by the implemented transitions.

The demonstration shall not claim complete accessibility conformance merely because controls are present. Acceptance shall examine the actual supported delivery journeys.

Common pointer and keyboard interactions shall respond immediately with local feedback, without waiting for authoritative server settlement. Supported drags shall show a recognizable source, compact preview, valid destination indicator and deterministic drop meaning. Large collections shall use bounded loading or virtualization so scrolling and dragging remain usable. Confirmed updates shall preserve eligible selection, scroll position, active filters and editing context; background reconciliation shall not interrupt typing or an active drag. Failed or uncertain mutations shall not leave a provisional state looking confirmed. Every essential drag operation shall have an accessible non-drag alternative with equivalent domain authorization and outcome.

### 14.5 Relational database model

#### 14.5.1 Purpose, identities and relationship rules

The database shall persist the business objects and relationships defined in §§3–13. Each principal object shall have its own table and an opaque, stable text `id`; references between objects shall use foreign keys rather than displayed names or work keys. Mutable objects shall carry a `revision` for the concurrency behavior in §§3.3 and 14.2. Operations that alter several related records shall commit them together or fail without leaving a partially applied domain change (§14.1).

The product hierarchy shall be **Product → Initiative → Epic → Story → Task**. These are distinct entities with explicit parent relationships. A Task belongs directly to one Story; it is not nested beneath another Task. Product planning, project delivery, Sprint proposal, Sprint admission, assignment and execution are separate relationships and shall not be inferred from a shared table or a display position (§§3.1–3.5, 4, 5 and 6).

The tables and columns below describe the primary persistence model and its functional meaning; they are not an inventory of every index, constraint or supporting table. The named database fields shall retain the meanings defined here regardless of which UI surface reads or edits them.

#### 14.5.2 Accounts, workspaces, products and projects

| Table | Principal columns and relationship | Requirement connection |
| --- | --- | --- |
| `accounts` | `id` is the stable user identity; `username` is the editable unique display/login name, `email` is the email identity, `password_hash` stores the credential verifier, `active` controls account availability and `revision` protects updates. | Account identity and profile (§13.1); authentication (§12.7). Changing `username` shall not change the IDs used in ownership, messages or audit. |
| `workspaces` | `id`, `name`, `standard_week_hours`, `revision`. The working-week basis supports capacity calculations, not Task point estimation. | Workspace context (§2); capacity units (§9.3). |
| `workspace_memberships` | `(workspace_id, account_id)` identifies a person's membership; `active` indicates participation and `weekly_available_hours` supplies the person's administrator-configured default weekly availability where defined; dated percentage overrides apply separately. | Workspace authorization (§12.7) and single-person capacity accounting (§9.3). Membership alone does not grant every project operation. |
| `products` | `workspace_id`, `name`, `goal`, `summary`, `archived`, `revision`. | Product selection, content and administrative lifecycle (§§3.1, 4.1.2 and 13.2). |
| `projects` | `workspace_id`, `product_id`, `project_key`, `name`, `revision`. Each project references one product; a product can have many projects. | Product-to-project delivery boundary (§3.1) and project administration (§13.2). `project_key` is human-readable, not the canonical identity. |
| `product_owners` | `(product_id, workspace_id, account_id)` records which authorized accounts own which products. | Product-owner backlog access and management (§§3.1, 4.1 and 12.3); it is distinct from a workspace role grant. |
| `project_workflow_rules` | `project_id`, `statuses`, `transitions`, `revision`. `statuses` shall be limited to `backlog`, `in_progress`, `review` and `done`; `transitions` defines the permitted movements among them. | Board columns and permitted Task movements (§6.3); a Task's state does not authorize an otherwise disallowed transition. |

#### 14.5.3 Product hierarchy, planning fields and Task execution

| Table | Principal columns and relationship | Requirement connection |
| --- | --- | --- |
| `initiatives` | `product_id` is the direct parent; `title`, `description`, `notes`, `rank`, `revision` describe and order Initiative lanes. | Product Overview, Prioritization and lane ordering (§§4.1.2–4.1.3). |
| `epics` | `initiative_id` and `product_id` establish the parent and product boundary; `default_project_id` identifies an optional recipient project; `work_key`, `title`, `description`, `business_value`, `horizon`, `rank`, `revision` support backlog cards and ordering. | Epic organization and Now/Next/Later/Done placement (§§3.5 and 4.1.3–4.2). Reprioritization is not Sprint admission. |
| `personas` | `product_id`, `name`, `description`, `attributes`, `revision` define reusable business personas. | Persona editing and Story filtering (§§4.1.4 and 4.3). A persona is not a user account, owner or security role. |
| `stories` | `epic_id` and `product_id` preserve hierarchy; `default_project_id` is the optional recipient project; `persona_id` links a persona. `work_key`, `title`, `narrative`, `description`, `acceptance_criteria`, `horizon`, `rank`, `product_complete`, `provisional_points`, `revision` represent product intent and early planning. | Storyboard, Story editing and product completion (§§3.4–3.5, 4.1.4 and 4.2). `provisional_points` is not a committed delivery estimate. |
| `tasks` | `story_id` is the required direct Story parent. `work_key`, `title`, `description`, `completion_criteria` describe execution work. `workflow_status`, `owner_id`, `story_points`, `completion_percentage`, `completed`, `blocked`, `reassignment_pending`, `reassignment_original_owner_id`, `revision` record its current execution state. | Outline, Board, shared Task editor, completion and ownership (§§3.4, 6.2–6.4 and 7). `story_points` is the authoritative delivery estimate; Story/Epic totals are calculated from Tasks. `workflow_status = done`, `completion_percentage = 100` and `completed = 1` shall represent the same completion condition, enforced bidirectionally (§3.4). |

The `horizon` on an Epic or Story expresses **product priority**. The `workflow_status` on a Task expresses **delivery progress**. `product_complete` on a Story is not evidence that all its Tasks have completed; `completed` and `completion_percentage` on a Task describe execution and must comply with the project's workflow rules (§§3.4–3.5, 4.1.4 and 6.3). Task cards do not have a shared priority `rank`; changing their display position inside one workflow column shall not create a persisted order (§6.3.3).

#### 14.5.4 Teams, project participation and People capacity

| Table | Principal columns and relationship | Requirement connection |
| --- | --- | --- |
| `teams` | `id`, `workspace_id`, `name`, `revision` define the team. | Team administration (§13.2). |
| `team_memberships` | `(team_id, account_id)` with `workspace_id` associates people with teams. | Team membership and project-access prerequisites (§§12.3 and 13.2). One person may belong to several teams without multiplying their available hours (§9.3). |
| `project_team_associations` | `(project_id, team_id)` with `workspace_id` associates a Team with a Project; `project_id` shall uniquely identify its one Team. One Team may have many Project associations. | Administration and project participation (§§12.3 and 13.2). Active membership in the Project's associated Team establishes Project participation. Permitted reads and actions remain subject to the account's role capabilities and applicable policies. |
| `sprint_teams` | `(sprint_id, team_id)` with `project_id` records the Sprint's single participating Team, inherited from the Project's required association. | Sprint creation and participation (§5.3.1), and team context in delivery views (§10.3). |
| `team_project_allocation_defaults` | `team_id`, `project_id`, `percentage` (0–100), `valid_from`, `valid_to`, `revision` define the Workspace administrator's time-bounded share of Team availability allocated to a Project; overlapping effective shares across that Team's Projects shall not exceed 100%. | Default-versus-override capacity presentation (§9.2). |
| `work_allocations` | `account_id`, `project_id`, `start_date`, `end_date`, `weekly_rate_unit`, `weekly_rate_value`, optional `epic_id`/`story_id`/`task_id`, `note`, `revision` record a person's allocation. At most one work-object reference is set; a record can instead apply to the project as a whole. | People editing, Monday–Sunday allocation intervals and hours/percentage units (§§9.1–9.3). Work allocations do not convert story points to hours. |
| `member_availability_periods` | `account_id`, `start_date`, `end_date`, `availability_percentage` (0–100), `revision` represent administrator-managed date-bounded overrides to the member's default weekly availability. Periods for one account shall not overlap. | Custom availability and Sprint Project-hours calculation (§§9.3 and 13.2). This is distinct from Team–Project shares and work allocations. |

There is **no direct Team → Story or Team → Task ownership relationship**. A team participates through its project and Sprint associations. A Story enters project delivery through a proposal/admission; an individual Task's `owner_id` determines its assignee. Project access additionally requires the applicable user, team, project and role relationships (§§5.2, 6.1, 6.4 and 12.3).

#### 14.5.5 Sprint proposal, admission and lifecycle

| Table | Principal columns and relationship | Requirement connection |
| --- | --- | --- |
| `sprints` | `project_id`, `workspace_id`, `name`, `goal`, `start_date`, `end_date`, `story_point_capacity` (default 30, editable by Delivery manager), `state`, `revision`. `state` is `draft`, `planned`, `active`, `completed` or `cancelled`. | Plan calendar, lifecycle buttons and Timeline (§§5.1, 5.3 and 10). |
| `story_proposals` | `story_id`, `sprint_id`, `proposed_by`, `proposed_at_utc`, `revision`. `story_id` is the primary key, so a Story has at most one current proposed destination. | Propose/Remove proposal in Plan or the product handoff (§§4.3, 5.2 and 6.2). The proposal is **not** Sprint admission. |
| `sprint_stories` | `(sprint_id, story_id)` identifies admission; `admitted_at_utc`, `removed_at_utc`, `revision` distinguish current membership from recorded removal. | Outline's **+ Sprint** and **Remove from Sprint** operations (§§5.2 and 6.2). |
| `sprint_tasks` | `(sprint_id, task_id)` with `story_id` ties each admitted Task to its admitted Story; `admitted_at_utc`, `removed_at_utc`, `revision` preserve the Task's Sprint participation. | Outline Task rows and the Board's executable Task set (§§5.2, 6.2 and 6.3). A proposal alone creates neither Story nor Task execution membership. |

The lifecycle is explicit: **product Story → optional Sprint proposal (`story_proposals`) → authorized admission (`sprint_stories` and `sprint_tasks`) → Task execution**. Admission shall validate Sprint state, matching product/project context, the Story's children, revisions and incompatible ongoing memberships. Removing admission shall preserve the Story, its Tasks and recorded history (§§5.2, 5.4 and 6.2). The product hierarchy does not change when a Story is proposed or admitted.

#### 14.5.6 Completion evidence and Pulse reporting

| Table | Principal columns and relationship | Requirement connection |
| --- | --- | --- |
| `sprint_baselines` | `id`, `sprint_id`, `captured_at_utc` identify the frozen kickoff snapshot. | Sprint Start and original commitment (§5.4). |
| `sprint_baseline_tasks` | `baseline_id`, `task_id`, `story_points`, `owner_id` store each committed Task's points and owner at kickoff. | Frozen commitment; values shall not be recalculated from current Task fields (§§5.4 and 11.3). |
| `sprint_lifecycle_events` | `sprint_id`, `previous_state`, `new_state`, `actor_id`, `recorded_at_utc` capture lifecycle transitions. | Sprint lifecycle and historical discovery (§§5.3, 10 and 11.2). |
| `sprint_scope_events` | `sprint_id`, `event_kind`, associated `story_id` or `task_id`, `previous_points`, `new_points`, `actor_id`, `recorded_at_utc` record Story/Task admission, removal and estimate changes. | Scope reconciliation and historical comparison (§§5.4 and 11.2–11.3). |
| `task_execution_events` | `sprint_id`, `task_id`, previous/new workflow status, percentage and completion, actor and time record actual Task transitions. | Burnup, burndown, velocity, throughput, cycle time and historical cutoff (§§6.3 and 11.1–11.3). |

These event and baseline records shall remain immutable reporting evidence. **Original commitment** comes from `sprint_baseline_tasks`; **current execution** comes from admitted Tasks and their current fields; **historical values** are reconstructed from recorded events. Proposals and provisional Story estimates shall not be counted again as achieved or committed Task points (§§3.4, 5.4 and 11).

#### 14.5.7 Messages, blockers, reassignment, reviews and For You

`work_messages` holds discussion for Epics and Tasks, not Stories. Exactly one of `epic_id` or `task_id` identifies its owner; `author_id`, `body` and `created_at_utc` store its author, content and time. The optional `flag` distinguishes an ordinary message (`NULL`) from `blocker`, `reassignment` or `review` messages. `work_activity_events` records changes to an Initiative, Epic, Story or Task using its corresponding object ID together with `actor_id`, `action`, before/after values and `recorded_at_utc`. These shared records point to explicit entity tables, not to a generic work-object table (§§3.3, 7.1–7.2 and 14.1).

The following fields have specific domain meanings:

| Condition | Authoritative columns and interaction | Requirement connection |
| --- | --- | --- |
| **Blocked Task** | `tasks.blocked = 1` marks the current Task as blocked. Setting it creates a `work_messages` row with `task_id` and `flag = 'blocker'` in the same transaction. Its `body` shall contain the mandatory nonblank reason entered through the Yes/No confirmation. Unblocking sets `tasks.blocked = 0` and **does not delete or alter** existing blocker messages. | Task signals and blocker action (§§6.3.1 and 7.3). |
| **Pending reassignment** | `tasks.owner_id` becomes the recipient; `tasks.reassignment_pending = 1` and `tasks.reassignment_original_owner_id` retain the pending state and previous owner. The Task belongs to the recipient's pool while pending, with no automatic timeout. Acceptance clears the two reassignment fields while retaining the recipient; refusal restores the original owner and clears them. The handoff confirmation shall create a Task message with `flag = 'reassignment'` and the mandatory reason; the Task fields, not that message, remain the authoritative assignment state. | Assignment responsibility and handoff (§§6.4 and 7.4). |
| **Review message** | A Task message with `work_messages.flag = 'review'` may be created only when its Task's `workflow_status` is `review`. The message remains historical discussion if the Task later leaves that state; the current For You Review projection includes it only under the applicable Review-state and access conditions. | Team review collaboration (§§6.3, 7.2 and 7.5). |

**For You (§8) is a projection, not a separately persisted notification domain.** It reads assigned Tasks in open Sprints using `tasks.owner_id`, identifies pending reassignment using `tasks.reassignment_pending`, obtains blocked Tasks using `tasks.blocked`, and reads flagged `work_messages` through the related Task and Sprint/project context. Relevant team members may discover blockers within their permitted delivery scope, and eligible recipients see pending handoffs in their own Task pool. No notification records, read/unread field, snooze state or independent attention lifecycle is required. The existing refresh/invalidation mechanism makes committed Task and message changes visible (§§7–8 and 14.3).

`attachments` records approved attachment metadata linked to an Epic, Story or Task through its corresponding ID (`filename`, `content_type`, `size_bytes`, `storage_location`, `recorded_at_utc`). It does not by itself establish an enabled upload operation (§7.5).

#### 14.5.8 Authorization, account security and operation reliability

| Tables | Principal columns and relationship | Requirement connection |
| --- | --- | --- |
| `roles`, `role_bindings` | Roles have `workspace_id`, `name`, `business_role`, `capability_ids`, `revision`. Bindings identify one role, an account **or** security group, and a `scope_kind`/`scope_id` (workspace, project or team). | RBAC capability grants, one effective role per workspace, and scoped authority (§§12.1–12.3, 13.3). Role name alone does not confer a recognized business responsibility. The Administration Role permissions panel shall explain each capability label and its restrictions (§13.3). |
| `security_groups`, `security_group_memberships` | Groups contain workspace accounts and may receive role bindings. | Group-derived effective roles, subject to the same single-role rule (§12.2). Security groups are not delivery teams. |
| product_owners | Explicit account–Product ownership relationships. | Product ownership is independent of the workspace role and Team-based Project participation (§§4.1, 12.3 and 13.2). |
| `security_policies`, `security_impact_reviews` | Scoped policy `settings`; reviewed proposals store `basis`, `projection` and validity times. | Policy enforcement, access impact review and simulation (§§12 and 13.3). A review does not grant access. |
| security_audit_events | Actor, resource, scope, action/result, changed values, reason and timestamps. | Administration audit inspection and export (§13.4). |
| `account_sessions`, `account_mfa_credentials`, `authentication_challenges`, `authentication_rate_limits` | Stored session digests/expiry/revocation, configured TOTP state, single-use invitation/recovery/MFA challenges and throttling buckets. | Authentication, protected sessions, MFA and invitations (§§12.7 and 13.1). |
| `operation_outcomes` | `(workspace_id, actor_id, operation_kind, operation_id)`, `intent_digest`, `state`, `receipt`, `revision` identify a recoverable mutation and its result. | Retry identity and uncertain-outcome handling (§§5.2, 14.1–14.2). |
| `workspace_invalidation_outbox` | `sequence`, `workspace_id`, `payload`, `created_at_utc`, `processed_at_utc` hold persisted change cues. | Authorized live refresh, not domain-data replication or an additional permission source (§14.3). |
| `personal_workspace_arrangements` | `(workspace_id, account_id, personal_context)`, `panel_widths`, `project_order`, `collapsed_columns`, `board_grouping`, `revision` persist individual display choices. | Personal UI state shall not change shared hierarchy, priority, membership or Task workflow (§§2.3 and 6.3.4). |

Authorization shall be evaluated using the authenticated account, role capabilities, product/project/team relationships, resource state and requested fields (§12). Database foreign keys and constraints protect structural relationships; they do not replace server-side authorization. All cross-entity mutations, including Sprint admission, Task blocker/message creation, reassignment resolution and history recording, shall use the transaction and revision rules in §14.


## 16. Explicit scope boundaries

The following earlier proposals shall not be represented as completed demonstration features:

- Multiple different roles per user within a workspace.
- Per-item audience editing for delivery Epics, Stories and Tasks.
- A configurable Subtask/Bug/Feature hierarchy and authoritative Story-point estimates on parent Stories.
- A complete private-scenario planning and atomic scenario-application journey through the current Plan route.
- Arbitrary partial-week work-allocation writes and detailed holiday/leave calendars (dated member availability-percentage overrides remain supported).
- A completed attachment upload/download journey, @mentions or mention-triggered notifications.
- Work-item date dragging/resizing in the active Timeline, complete standalone dependency authoring, release assembly, release-content editing and automatic downstream rescheduling.
- Universal bulk commands, structured work clipboard import, a global command-execution palette exposed through the removed side-menu box (global object search remains supported), or complete keyboard spatial navigation across every canvas.
- Detached trays, immersive/compare inspector modes, arbitrary pinned-field layouts or presence indicators as guaranteed user-facing functions.
- Blocked-work history, Workload distribution or Scope changes as available Pulse dropdown entries.
- Passkeys and enterprise SSO.
- Offline operation, guaranteed recovery of every unsaved draft, or conflict-free automatic merging of arbitrary edits.

Persisted records and protected server interfaces may support parts of these areas. They shall be assessed separately before being added to the implemented user requirements.

## 17. Acceptance journeys

These journeys define the connected behavior to demonstrate. They are acceptance criteria, not a statement that every current automated test passes.

### A. Product definition to delivery

1. Sign in as a provisioned Product owner.
2. Open an owned product and inspect its Initiative/Epic structure.
3. Create or refine a Story, select a persona and acceptance criteria, and organize its horizon.
4. Make the Story available to a valid recipient project without destroying its product parent.
5. Propose or admit it through the permitted planning/delivery action.
6. Verify that the same Story identity and child Tasks appear in the relevant delivery view.

### B. Planning and lifecycle separation

1. Sign in with a planning-eligible role and choose a project locally in Plan.
2. Inspect the calendar and propose an eligible Story to a Sprint.
3. Confirm that a proposal is distinct from admitted Sprint work.
4. Check that a user with only planning authority cannot edit Sprint record dates or start/complete the Sprint without the corresponding capability.
5. Adjust Sprint story-point capacity as an authorized Delivery manager; verify green through 90%, yellow through 100%, red above 100%, and no admission block when over capacity.
6. Use the authorized lifecycle action and verify its recorded baseline/history and state.

### C. Shared execution and ownership

1. Open the same Sprint as a Product owner, Delivery manager and participating Contributor.
2. Confirm that their project/Sprint read access exposes the same admitted work.
3. Confirm that the Contributor's owned Tasks are visibly distinguished and only eligible Tasks are draggable.
4. Inspect a Task through Board and Outline and confirm the same editing form and field restrictions.
5. On Board, set workflow and percentage separately and verify their independence below 100%; setting either `done` or 100% shall set both and the completed flag, and reopening shall require a lower percentage.
6. Verify a Delivery manager can change state, percentage and Done for all eligible managed Sprint Tasks, but a Contributor cannot do so on a teammate's Task; the Product owner may edit/split eligible Task content but cannot operate execution controls.

### D. Collaboration and attention

1. Open the mandatory reason Yes/No confirmation for Blocker, cancel once, then confirm and inspect the red Task flag and the Task-owned flagged reason message didn't appear. Repeat with a supplied reason and verify that it appears in the message. Confirm that unblocking does not remove historical blocker messages.
2. Confirm the supported management attention in For You.
3. Reassign an owned Task as a Contributor through the Yes/No mandatory-reason form; verify the flagged Task message, green handoff tag and recipient ownership while pending.
4. Accept or refuse the handoff through the recipient's authorized controls.
5. Comment on another accessible team Task in Review and inspect the purple review message and relevant attention; verify Story forms have no comment controls and non-Review teammate Tasks cannot be commented on by Contributors or Product owners.

### E. Administration and access

1. Create/configure a Product and associate an eligible Product owner. Create a Project by selecting its Product and required Team. Verify that both associations are displayed in Administration → Projects. Change the associated Team and confirm that the Project retains exactly one Team, that the same Team may serve other Projects. Project participation switches to the newly associated Team's active members without creating separate Project grants; verify that role capabilities continue to restrict actions.
2. As Workspace administrator, associate exactly one Team per Project across multiple Products, allocate one Team across several Projects at editable percentages, and reject a total overlapping share above 100%. Set default working hours and non-overlapping custom member availability percentages; inspect resulting Project Sprint hours.
3. Inspect and change the user's single workspace role through the supported review. In the Role permissions panel, confirm that each permission label has an identifier, meaning and restriction; verify the §6.4 execution/comment rules despite a broad role capability.
4. Verify both visible action eligibility and rejection of an unauthorized direct API operation.
5. Inspect the resulting dense audit entry and authorized CSV export.
6. Verify that workspace administration alone does not grant routine delivery permissions.

### F. Historical delivery analysis

1. Open Pulse with a current Sprint or the initial current-period scope.
2. Expand the dates and confirm that the report request no longer contains a single-Sprint restriction.
3. Inspect multiple historical burnup, burndown, progress-burndown and velocity curves; paginate a long result.
4. Compare two older Sprints without retaining the initial current-date restriction.
5. Open recorded values and authorized contributing work; distinguish missing evidence from zero.
6. Export only when independently authorized for the same confirmed selection.

### G. Global search

1. Open global search from navigation and keyboard shortcut without leaving the workspace; inspect object-type grouped results and navigate with keyboard arrows/Enter.
2. Open an authorized Story/Task result through the same shared editor and retained delivery context; confirm that inaccessible records are not disclosed in search results or previews.

### H. Product presentation and shared-popup permissions

1. Verify the three Product Backlog layouts against §4.1.1: the Product Overview goal/summary, Personas panel and Initiative list; the Initiative-lane/horizon-column prioritization grid; and Storyboard's Epic columns, Story horizon rows and contained scrolling. Use variable product content rather than fixed sample records.
2. Open the same Story or Task from its supported product, planning, delivery and reporting entry points. Confirm that the common object form, canonical identity and field meanings remain consistent.
3. Inspect a Task as a Product owner and verify editable content, read-only execution controls and separately permitted comments. Inspect it as a Delivery manager and as its owning Contributor and verify the corresponding control-level differences.
4. Inspect another accessible Contributor's Task in Review and verify that permitted commenting does not enable content or ownership edits.
5. Attempt a field/action outside the current permission projection and verify server rejection even if the browser control is manipulated. Confirm that saving another field does not submit disabled fields as unintended edits.
6. Save an authorized change and confirm that the other representations show the same resulting object. Check pending/unsaved-input behavior and mutually exclusive activity/attachment detail panels.

### I. Direct manipulation

1. Inspect an Epic or Story with a normal click, then initiate its permitted pointer or keyboard drag without accidentally invoking an embedded action menu.
2. Move an Epic between priority horizons and a Story between eligible Epic/horizon cells. Confirm the resulting parent, horizon and identity through the common popup.
3. Test before-card insertion and cell-body append, including an eligible selected group. Confirm that an incompatible work type is not accepted.
4. Cancel a drag or drop outside a valid target and verify that it does not persist a move.
5. Exercise a rejected/stale product move and confirm its supported error/reload behavior rather than a false confirmed result.
6. Propose a Story through Plan and transition an owned Task through Board. Confirm that these gestures perform their distinct planning and execution operations, without introducing shared Task ranking or additional permissions.
7. Verify fast preview/hover feedback, accessible non-drag alternatives, stable selection and scrolling through successful mutations, and clear reconciliation of rejected/uncertain operations without interrupting active typing.

### J. Product Backlog menu behavior

1. Open and dismiss the Initiatives, Storyboard and available object menus without selecting an action; confirm that no shared data changes.
2. Verify each menu's entries and visibility against §4.4 for a readable object, a management-capable object and a restricted/pending action. Confirm that Edit opens the shared permission-aware form rather than granting edit authority.
3. Use Show Done/Hide Done in each applicable view and confirm that it changes presentation without completing or deleting work.
4. Open Move / reprioritize, Split and Delete, cancel each before confirmation and confirm that source work is unchanged. For an eligible committed operation, verify the specifically described move/replacement/deletion outcome.
5. Use Send to Outline and verify its visible Project/Proposed Sprint destination, proposal result and separate admission step. Remove an eligible proposal and verify that the Story itself remains.
6. Follow a Story's named Sprint Outline entry and verify its project/Sprint context. Confirm that a status badge alone does not act as an undocumented menu.
7. Exercise popup selectors, footer actions and unsent-comment safeguards, confirming their independent control permissions and supported cancellation/result behavior.
8. Prioritize Epic-bearing Initiative lanes using the primary side-arrow controls. Confirm the persisted lane order, disabled boundary states and retained Epic parents/horizons; use drag or Move / reprioritize only for the distinct individual parent/horizon/order operation.

### K. Plan layout, proposals and Sprint controls

1. Verify Plan against the two-region layout in §5.1, including the Available Stories rail, explicit local Project scope, Epic expansion, date-grid calendar and the selected-Sprint panel directly below it. Change Project scope and confirm that the calendar and available work update together without showing the previous project's selected detail as current.
2. Use Initiative and Search Stories to find a Now Story. Open its action menu and shared popup; confirm the provisional estimate, derived Task estimate and existing-proposal signal keep their distinct meanings.
3. Propose through both an eligible Sprint drop target and Propose to Sprint. Confirm the same proposal result and retained product parent, with no implicit admission. Cancel a drag and dismiss a menu to confirm no mutation.
4. Inspect/remove a Proposed Backlog Story through its menu; confirm that the Story remains in the product model. Exercise a rejected and an unconfirmed proposal and verify the described reconciliation/Retry state without duplicate operations.
5. Create a Sprint using an associated project/team and valid dates. Cancel an unsaved draft, reject invalid inputs and confirm a valid creation produces/selects a Draft in the correct period.
6. Check Edit, Mark Planned, Start, Complete and Cancel Sprint against their capability/state table. Verify dialog cancellation, kickoff prerequisites and independent field permissions. A user with planning authority alone shall not obtain lifecycle/date-edit authority.
7. With permitted Sprint creation/date authority, resize an unclipped Draft/Planned boundary by pointer and keyboard. Verify preview, ordered dates, cancellation and confirmed save; confirm that Active/closed bars and read-only planners do not gain handles.
8. Change Quarter/Year, navigate periods and use Today. Verify that these controls change discovery/presentation while the recorded Sprint dates, membership and surrounding work identities remain unchanged.
9. Confirm the Sprint capacity indicator uses admitted Task points, editable capacity and the specified three color bands; missing estimates are not silently zeroed and time allocations stay independent.

### L. Outline admission, hierarchy and popup consistency

1. Open Outline with a project and no selected Sprint. Choose a Sprint directly through its selector; verify current-first date ordering, search, further pages and exclusion of future-start delivery choices.
2. Verify the goal/proposed-work rail and the Story/Task matrix against the layout in §6.1.1 and §6.2.1. Confirm Story horizon colors match Storyboard, Task ownership uses a thicker existing-color border, and Story/Sprint estimate badges derive from Tasks.
3. Open the same Story/Task through its title and Edit menu entry. Confirm the shared form, per-control permissions, Task-only commenting and no Story comment composer. Verify that a Delivery manager can read a proposed/admitted Story in their managed Project and create its child Task without editing Story content. Close an unsaved form without changing content.
4. Add an eligible proposal using + Sprint and remove it using Remove from Sprint. Verify the correct Story and child Task memberships, separate proposal state, retained Epic/identities and unchanged frozen kickoff baseline. Reject conflicting/stale membership without claiming a successful move.
5. Create a permitted child through + Task. Confirm its fixed Story parent and delivery context; cancel another draft and confirm no extra Task exists.
6. Remove a proposal without deleting its Story, navigate with Review in Plan without a mutation, and inspect Activity and attachments with mutually exclusive panels and disabled uploads.
7. Exercise unavailable proposed-work access and failed totals/page loading. Verify explanatory states, supported Retry/continuation and retention of the selected project/Sprint and already displayed work.

### M. Board execution, menus and contained presentation

1. Verify the Board against the workflow-column layout in §6.1.1 and §6.3.1 at wide/narrow widths. Confirm proportional columns with minimum usable width, compact Task cards, contained column scrolling and the counts/personal-status strip at the bottom.
2. Open a Task by click, keyboard and Inspect. Confirm the same popup used by Outline. Compare permitted Move to entries for a Contributor's own Task, a teammate's Task, a Product owner and a Delivery manager.
3. Drag an eligible Task to a permitted column using pointer and keyboard controls. Confirm its thicker border/handle, valid/invalid target feedback and recorded transition. Cancel another drag and drop within the same column; confirm neither produces a shared rank/state change.
4. From the always-standup Board, let a Delivery manager change workflow, percentage and Done on eligible managed Tasks. Let a Contributor operate only assigned Tasks, and test non-owner Review comments separately. Exercise Cancel and Confirm on a Done/reopen transition; verify the required Done/100% coupling.
5. Exercise stale eligibility, a rejected transition and an unknown response. Verify inspectability, recovery feedback and protection against repeating an unconfirmed move as a new operation.
6. Collapse/expand a column and inspect its persistence status. Confirm that personal presentation does not change shared work or imply success of a separate Task save. Verify blocked/completed indicators and cross-view refresh after a confirmed update.

### N. Timeline calendar and delivery continuity

1. Verify Timeline against the project-lane calendar layout in §10.1: authorized project labels and counts, Sprint bars, lifecycle legend, date-axis header and visible interval. Confirm that a different globally selected project does not silently filter this calendar and that inaccessible project Sprints remain undisclosed.
2. Exercise Week, Month, Quarter and Year, Previous/Next period, Today and calendar scrolling. Verify the specified boundaries, chronological/overlap layout and that no recorded Sprint dates change.
3. Select a bar using pointer and keyboard; inspect its dates, goal, participating teams, Task summary and paged Story summaries. Confirm missing values remain explicit and percentages are not presented as velocity.
4. Close the panel and verify it does not delete/change the Sprint. Reopen it, use Open Sprint Outline and Open Board, and confirm both destinations retain the correct project/Sprint/work identities and their own control permissions.
5. Confirm read-only access has no Sprint resize, work-item scheduling or lifecycle commands. Verify denied/unavailable posture, calendar/detail failures and continuation retries without leaking work or substituting another selection.

### O. Combined security model and changed authority

1. Give an account one workspace role and membership in a Team associated with a Project. Confirm the expected Project delivery visibility without creating any separate Project grant. Remove the Team membership or change the Project's associated Team and verify that Project access is revoked. Confirm that retaining a role or Task assignment does not bypass the lost participation, and that role capabilities independently restrict actions.
2. Assign an eligible Product owner to one product. Confirm that product's hierarchy is readable without per-item audiences, an unrelated product is undisclosed and project delivery still requires membership in the Project's associated Team and applicable role capabilities.
3. Attempt a direct/group binding that would introduce a second effective workspace role. Confirm rejection rather than accumulated capabilities. Confirm that a renamed custom role does not acquire recognized business-role rights from its label.
4. Compare the same Task popup and Board card for an owner, Delivery manager and Contributor. Verify readable shared Sprint work alongside different content, execution, comment, recipient and drag controls; attempt disallowed field/action changes directly against the API and confirm enforcement.
5. Separate `sprint_plan`, `sprint_create`, `sprint_start` and `sprint_complete`; verify that discovery, proposal, record editing and lifecycle commands obey their distinct grants. Verify that administration admission alone grants no delivery reading.
6. Apply an explicit policy restriction and inspect the supported effective-access/impact result. Confirm that a positive role grant does not override the applicable denial. Exercise unavailable decisions without enabled actions or unauthorized disclosure.
7. Persist a supported role/policy change and verify it after ordinary page reload/backend restart. Open a review/popup, change its required authority/basis elsewhere and verify that its protected write cannot use the stale browser projection as authorization.
8. Verify read/export separation, current authorization of historical report data and recipient checks on live cues. Revoke a session/access relationship and confirm subsequent protected use is rejected without treating a saved view or reference as a grant.
9. Confirm that only recognized Workspace administrators may change Team–Project associations, Product–Project links, allocation percentages, member availability or default working week, regardless of a Delivery manager's managed Team/Project count.
``````````