# From Sports Fest to a Distributed Disciplemaking Ecosystem

## Strategic Architecture Direction for 2027 and Beyond

**Date:** December 4, 2026  
**Status:** Draft for maintainer review; records the walk-and-talk direction, not an authorization to deploy or refactor.  
**Home:** `i12know/vaysf`, `docs/STRATEGIC_ARCHITECTURE_2027.md`  
**Companion:** [VAYSF ministry vision](VISION_DISCIPLESHIP.md) and [Jlife framework direction](https://github.com/i12know/jlife-platform/blob/main/docs/framework-direction.md).

## 1. Why we are doing this

Sports Fest has established a platform for bringing hundreds of people from local churches together through sports and play. The 2026 operational snapshot showed 19 participating churches and 581 registered participants, not an audited attendance total. The next step is not simply a better tournament or more application users. It is to equip Christians to reach and disciple their friends through relationships that continue before, during and after the event.

The tournament is the front porch, not the destination. A Christian who invites a non-Christian friend can become an intentional disciplemaker, supported by their church representative and pastor. We want to equip that Christian with relevant studies, prayer prompts, coaching, opportunities to form a Huddle, and ongoing encouragement and accountability. The friend is a person to love, not a conversion metric. God works through His people; technology helps them notice, remember and follow through.

**Ministry initiatives come and go; disciplemaking relationships continue.** A future art camp, discipleship camp, leadership conference or other initiative should be able to connect to those relationships without requiring us to rebuild the discipleship infrastructure.

## 2. Governing principles

- The local church owns responsibility for disciplemaking. VAY provides infrastructure, resources, training and coordination rather than replacing pastoral oversight.
- Church representatives already coordinate their churches' Sports Fest participation. Together with pastors, they are natural candidates to coordinate ongoing sports ministry and coach willing disciplemakers. The actual allocation of these roles is a local church decision.
- Christian inviters are a priority for equipping; they are not necessarily the only discipleship audience. Participation in sports must not depend on accepting discipleship follow-up.
- A person, an application login, an event registration and a discipleship contact are different records. Preserve identity across events without assuming that registering creates an account or authorizes cross-ministry sharing.
- Preserve the proven VAYSF business rules and workflows. Reuse before rewriting. Keep human authority over exceptional identity cases, approvals, consent and scheduling.
- Observability before automation: the operator must be able to discover, diagnose and correct the unexpected. Cloud deployment is an option, not a 2027 prerequisite.
- Validate reusable frameworks against actual ministries rather than prematurely building a universal system. Protect the LATOC launch and existing Sports Fest production service.

## 3. Target logical architecture

These responsibilities are the working direction, not a final data contract or physical topology.

| Component | Responsibility | Boundary |
| --- | --- | --- |
| ChMeetings | Canonical administrative person, household and church records; existing registration, group permissions and payment workflows | Preserve the current authoritative intake until a supported replacement is proven; do not maintain competing people masters |
| VAYSF plugin | Sports operations, approvals, eligibility, rosters, badges, schedules, results and public-safe event data | Keep sports rules and data contracts out of generic Jlife components |
| VAYSF Python middleware | Trusted synchronization, identity resolution, validation, scheduling, reporting and orchestration | Reuse existing tested Python logic; retain CLI and human review |
| Jlife deployment framework | Repeatable WordPress installation, staging, release, backup and recovery | Reusable even for sites that do not use discipleship plugins |
| Jlife discipleship engine | Modular authentication, Scripture, resources, studies, invitations, reminders, reflections and eventually Huddles and the Disciple.Tools bridge | No mandated common user interface; church or initiative-specific presentation is allowed |
| Disciple.Tools | Church-owned ministry contacts, relationships, assignments, Huddles/groups as appropriate, follow-up and coaching history | Scope access by church and role; avoid unnecessary copies of pastoral records |
| Ministry-specific themes and applications | Public content, branding, event workflows and personalized mobile experience | Consume stable interfaces rather than direct access to another application's database |

A logical view (not a network diagram):

- Sports Fest, LATOC and future event applications consume appropriate reusable Jlife capabilities.
- ChMeetings supplies authorized administrative identity and registration information to event operations.
- VAYSF supplies sports data to the Sports Fest site and authorized external clients, including possible church-owned applications.
- A participant can choose to enter an ongoing discipleship relationship with a local church; the church's Jlife and Disciple.Tools environment supports that relationship across events.
- VAY can equip church leaders and receive appropriate aggregate reporting without automatically gaining access to every church's pastoral data.

## 4. Three tangible 2027 deliverables

### A. New Sports Fest website

Target hostname: `sportsfest.vayhub.org` (proposed; DNS, hosting and routing not yet verified). Establish a new isolated environment using the Jlife deployment approach. Evaluate Multisite and a Sports Fest-specific theme. Keep `sportsfest.vayhub.us` serving the existing site until cutover is approved.

First preserve functional parity: public information, registration guidance, church and pastor workflows, validation, eligibility, insurance intake, rosters, badges, Bible Challenge, scheduling, live results and standings. Inventory the 36 previously observed pages, shortcodes, Divi dependencies, integrations and existing event archives before choosing what to migrate, retain or retire. Preserve existing URLs or provide tested redirects when appropriate.

2027 intake should capture `Invited by` and `Where are you at` according to issue #350, resolve a person before creating a new identity according to #351, preserve consent and approval workflows and keep church-specific permissions. Do not enable ChMeetings automatic person creation contrary to the November 13 decision. Do not assume a web app must replace the ChMeetings form; evaluate what its API can actually support, including editing sport selections, family/guardian workflows and restricted church access.

**Acceptance:** Existing essential workflows operate end to end on staging; new intake is tested with returning participants, new people, shared guardian contacts and ambiguous cross-church matches; backups, rollback and cutover are exercised; owners approve the release. The registration opening date and scope cutoff still need confirmation.

### B. Scheduling Helper (operator pilot)

Preserve the substantial existing Python scheduling pipeline and CP-SAT solver. Use the existing HTML/Plotly mockup recalled during the walk, once located and reviewed, and the existing [Scheduling Helper PRD](PRD_SCHEDULING_HELPER.md) rather than restarting the design.

The scheduler should have a practical browser-based interface for viewing and adjusting event constraints, matchups, venues, allocations and schedules; it should expose conflicts and the consequences of late changes. Keep humans authoritative over schedule decisions and publication. Use the 2026 artifacts and a real scheduler's 2027 workflow to learn which operations are trustworthy and which remain experimental. Keep CLI and Excel fallback paths until the new workflow earns trust.

**Acceptance:** A real scheduler exercises the pilot on representative historical data and then alongside the actual 2027 scheduling process; manual changes and their provenance are recorded; generated results can be compared with human-approved schedules; final publication remains an explicit decision. Do not promise autonomous scheduling or discard working code if the pilot reveals missing rules. The exact mockup path and coverage are not verified.

### C. Participant-facing mobile web experience and Redemption Point pilot

Provide an optional, mobile-first Sports Fest experience with useful event information (for example personal teams, games, schedules, results, badge and registration status where authorized). Public information should remain available without an account. Avoid assuming a native app or requiring all athletes to sign up for Jlife. Investigate existing SuperPWA behavior and decide whether installability adds value.

At Redemption Point, invite a small group of willing Christians who are reaching out to non-Christian friends. Give them a church-centered pathway to pray, prepare, use relevant discipleship studies, form Huddles where appropriate, and receive ongoing coaching from designated leaders. The church can follow up on accepted relationships and commitments across the event boundary. Do not require all participating churches to adopt the pilot in 2027.

Start before the tournament if ministry readiness permits. Learn from actual use, including how much administrative friction volunteers experience and whether the resources help them follow through. Preserve access to sporting functions irrespective of faith or follow-up preferences.

**Acceptance:** A willing disciplemaker can be equipped, connect a consenting friend to a Huddle or other appropriate follow-up, and receive coaching under church oversight; the church can retain the relationship after the event. Participants can decline follow-up without losing sports access. Access isolation and guardian consent are tested. Huddles and the D.T. bridge are dependencies to validate, not capabilities assumed complete today.

## 5. Extensibility test: a year-two art camp

Suppose VAY launches an art camp in 2028. It has its own promotions, content, registrations, activities, schedules and event-specific software. It should be able to adopt the Jlife deployment framework and selected discipleship plugins without installing sports-specific rules, copying the Sports Fest database or rebuilding the church's Huddles.

A person who was invited to Sports Fest in 2027 and attends the art camp in 2028 should be recognized through authorized identity resolution; their existing church-owned discipleship relationship should continue. Joining an event does not grant access to another ministry's data or constitute permission for follow-up.

This is an architectural fitness test, not a commitment to build the art camp. We should use it to evaluate where shared components end and ministry-specific code begins.

## 6. Open architecture decisions and guardrails

| Decision | Working direction / evidence required |
| --- | --- |
| Installation topology | Test the existing single-site option and a new Multisite installation. A WordPress network shares users, while site membership and roles differ. Network administrators retain broad access; separate installations may be needed for stronger church boundaries. Existing Jlife ADR 0001 and the framework's independent-tenant direction govern until formally revised. Do not assume Sports Fest owns church subsites. |
| Church deployment and identity | Determine whether RP uses a separate installation, a shared network subsite, or another authorized integration model. Preserve the ability for churches to operate independently. Review D.T. Site Links and aggregate network reporting where applicable; neither implies universal SSO or automatic contact synchronization. |
| Cross-event identity | Define stable references with tenant/organization context, alias reconciliation, identity review and account-link authorization. Never equate email equality with identity, especially for siblings or guardians. |
| D.T. contact lifecycle | Reconcile the initial desire to capture all Sports Fest participants with Jlife's proposed rule to create D.T. contacts only when a real ministry relationship begins. Distinguish a ChMeetings participant record from a D.T. ministry contact. Do not resolve this policy by silently importing the entire registry. |
| Intake and API | Review form-submission limitations, supported API operations, triggers, rate limits, permission scope and registration edits. The 2026 repo review recorded no forms API; ChMeetings published a read-only one in December 2026 (not yet verified in the VAY SM tenant). Verify present capabilities before choosing a front end. |
| Data sharing and consent | Separate sports participation from voluntary discipleship follow-up; honor revocation and existing minor/guardian policy. Use the least necessary information, access scopes, explicit church affiliation and an audit trail. Self-reported faith stage is not a judgment of maturity. |
| Middleware automation | Keep manual control initially. Add structured job history, freshness, warnings, record-level changes, dry runs, exception queues, safe retry and pause controls before unattended writes. Test scheduled and event-driven work separately from long-running hosting. Hosting capability remains unverified. |
| Mobile surface | Compare Sports Fest PWA and church-owned interfaces; use #357's stable public-safe API direction. Do not force a common theme, share private caches, or assume LATOC group permissions are sufficient for church-level separation. |

## 7. Implementation sequencing and release gates

1. **Foundation discovery:** verify repository-to-production integrity, inventory workflows, confirm new domain and hosting, review backups and restore into a restricted environment, establish isolated credentials and safe synthetic data. Identify the registration opening date, owners and acceptance reviewers.
2. **Compatibility proof:** install VAYSF and selected Jlife plugins on disposable single-site and Multisite configurations; test Divi/theme, authentication, routing, caching, access isolation, migrations and restore. Review cross-repository ADRs before choosing topology.
3. **Registration-ready release:** build the agreed baseline site and intake improvements; validate ChMeetings round trips, person resolution, guardian handling, church permissions, approval and rollback. Preserve production registrations during migration. No test messages or writes to live ChMeetings from staging.
4. **Parallel pilots:** develop the scheduling operator experience and RP discipleship/mobile pilot on their own schedules. Neither should jeopardize the core registration opening. Release only capabilities that pass the relevant gates.
5. **Event readiness and post-event review:** rehearse high-risk operational flows, maintain support and fallback paths, archive the season, evaluate actual pilot adoption and coaching outcomes, then decide what is ready to extend to other churches.

## 8. GitHub work alignment

Reuse existing issues first. The following links are known from the repository review during the conversation; verify current states and child dependencies before implementation.

| Workstream | Existing anchors | Next action |
| --- | --- | --- |
| Identity and intake | [#307](https://github.com/i12know/vaysf/issues/307), [#350](https://github.com/i12know/vaysf/issues/350), [#351](https://github.com/i12know/vaysf/issues/351), [#314](https://github.com/i12know/vaysf/issues/314) | Align the 2027 form and person-resolution path; include consent and verified-role dependencies |
| Scheduling | [#272](https://github.com/i12know/vaysf/issues/272), [PRD](PRD_SCHEDULING_HELPER.md) | Locate mockup, review existing spikes #273-#279 and plan human-scheduler pilot |
| Participant app and API | [#357](https://github.com/i12know/vaysf/issues/357) | Review in light of Jlife web capabilities and church-owned clients; define public versus authenticated data contracts |
| Notifications | [#313](https://github.com/i12know/vaysf/issues/313) | Align with reusable Jlife notifications; choose channels and consent/preferences rather than prematurely buying a gateway |
| Season archive | [#354](https://github.com/i12know/vaysf/issues/354) | Preserve 2026 records before migration or reset |
| Jlife framework | [Jlife #168](https://github.com/i12know/jlife-platform/issues/168), [#326](https://github.com/i12know/jlife-platform/issues/326), [framework direction](https://github.com/i12know/jlife-platform/blob/main/docs/framework-direction.md) | Review identity tiers, topology, deployment profiles and Huddles/D.T. dependencies with Jlife maintainers |

**Proposed coordinating epic (not yet created):** `Sports Fest 2027: Jlife-enabled modernization and local-church disciplemaking pilot`. Link this document and existing issues above rather than duplicating them. After reviewing the backlog, add narrowly scoped children only where missing: (1) production baseline and safe migration/compatibility spike, (2) Sports Fest theme and parity acceptance, (3) RP pilot design and church data ownership, (4) cross-repository interface and identity review, and (5) release and pilot evaluation gates. Each child should have an owner, dependencies, acceptance criteria, and an explicit status as investigation or implementation.

This is a public repository. Keep credentials, private paths, participant data, infrastructure secrets and sensitive operational evidence in approved private storage; verify git exclusions before adding such notes. Do not commit live data or secrets.

## 9. Measures of success

- **Operational:** a reliable registration-ready site, preserved historical data, tested recovery, improved operator visibility and useful scheduling assistance demonstrated with a real scheduler.
- **Participant:** practical mobile access and clear, optional pathways to participate; no unnecessary extra account or registration burden.
- **Ministry:** willing Christian inviters equipped and coached; consenting friends engaged in real relationships; Huddles or other follow-up sustained under local church ownership. Use observable commitments and qualitative ministry feedback, not numerical spiritual scores.
- **Architecture:** a second real consumer of reusable Jlife capabilities with clear boundaries, a credible path for another event, and no unnecessary coupling to Sports Fest or LATOC.

Success in 2027 is not completing every element of the long-term vision. It is laying a trustworthy foundation, preserving what works and demonstrating the ministry model at a manageable scale.

## References and provenance

- December 4, 2026 Sports Fest walk-and-talk and read-only production discovery notes (private working notes; no sensitive values reproduced here).
- [Architecture](ARCHITECTURE.md), [2026 architecture review](ARCHITECTURE_REVIEW_2026.md), [2026 retrospective](RETROSPECTIVE_2026.md), [vision](VISION_DISCIPLESHIP.md), [identity-first intake decision](DECISION_2027_IDENTITY_FIRST_INTAKE.md), [ChMeetings API migration/review](CHMEETINGS_API_MIGRATION.md).
- [Jlife framework direction](https://github.com/i12know/jlife-platform/blob/main/docs/framework-direction.md), including its accepted versus proposed decisions.

This document supplements rather than supersedes existing approved decisions. Where a proposal conflicts with an accepted ADR or policy, obtain maintainer review and update the governing documents before implementation.
