# How the rework-risk model works, start to finish

Read this top to bottom. No term is used before it is explained, and every
number in it was measured rather than assumed.

To keep it concrete, one real pull request runs through the whole document:

> **[airalab/robonomics#500](https://github.com/airalab/robonomics/pull/500)**
> — *"Document robonomics-runtime-subxt-api and remove obsolete metadata
> crates"*, written by Copilot in a Rust repository. It was sent back for
> changes. We will follow it from a raw row in a dataset all the way to a
> final score.

---

## Part 1 — The problem, and who has it

Picture a maintainer of a mid-sized open-source project. A year ago they got
the occasional pull request from a human contributor. Now Copilot, Claude Code,
Cursor and Codex open pull requests against their repository every day. The
volume went up perhaps tenfold; the number of hours in their evening did not.

They cannot review everything carefully. So they skim, and they guess, and
sometimes they merge something that needed another look.

**The question this model answers:** *at the moment a pull request opens,
before any human has looked at it, how likely is it that a reviewer will send
it back for changes?*

Answer that well and the maintainer stops guessing which to read first.

### The teaching-assistant version

You are a teaching assistant. 100 assignments come in. You have time to grade
20 carefully. Some have mistakes; most are fine.

- **Grade 20 at random** → you see about 20% of the ones with mistakes.
- **Grade the 20 with the highest scores from our model** → you see about
  **53%** of them.

### One wording rule, because it is easy to get wrong

**The model does not catch anything.** It puts a number on each pull request.
Sorting by that number, and deciding how far down the list to read, is done by
a person. So the honest sentence is:

> *"Of the pull requests that really were sent back, 53% of them were in the
> top fifth by score."*

Not *"the model caught 53%."* It scored and ordered; the reviewer did the
catching. This distinction matters for the whole design, and Part 10 returns
to it.

### What this is deliberately not

- **Not** a gatekeeper. It never approves, blocks or merges anything.
- **Not** a reviewer. It writes no comments and fixes no code.
- **Not** a verdict on agents. "Copilot is worse than Codex" is a different
  question needing a different experiment.

It forecasts, orders and explains. A human decides.

---

## Part 2 — The raw material

Everything starts with a public dataset called **AIDev**: a collection of pull
requests opened by AI coding agents on GitHub, with their reviews, comments and
commits.

```
repo     hao-li/AIDev-7.6M
pin      87c6c3b38ecaf4d689ac9d88c1905af44480aae7
cutoff   31 March 2026
```

**361,296 pull requests**, by six agents:

| agent | PRs |
|---|---|
| Claude_Code | 172,597 |
| Copilot | 98,384 |
| OpenAI_Codex | 62,731 |
| Cursor | 12,908 |
| Devin | 11,219 |
| Google_Jules | 3,457 |

### Why that long hex string matters

That `pin` is a specific commit of the dataset, and we never move off it.

The dataset is marked work-in-progress upstream. On 19 October 2026 its main
branch moved and **an entire table was deleted within one afternoon**. If our
scripts had simply said "fetch the latest", our numbers would have silently
changed underneath us. Worse has already happened on this project: a version
check once returned a plausible wrong answer and the team measured the wrong
dataset version for weeks.

So the pin is written to a file next to the downloaded data, and every stage
reads it from there rather than hardcoding it. A pin that lives in two places
eventually disagrees with itself.

### Stage 1: pulling it down (`dataset/`)

A separate small project downloads 11 tables once to local parquet files:

| table | rows | what it is |
|---|---|---|
| `pull_request` | 361,296 | the PRs themselves: title, body, author, agent, dates |
| `pr_reviews` | 541,831 | formal reviews — approve / comment / request changes |
| `pr_review_comments` | 291,248 | comments attached to specific lines of code |
| `pr_comments` | 676,098 | ordinary conversation on the PR |
| `pr_commits` | 1,718,829 | which commits belong to which PR |
| `pr_timeline` | 2,910,807 | events: merged, closed, force-pushed, made ready |
| `repository` | 25,402 | language, stars, forks, licence |
| `all_user` | 399,962 | account age, followers |
| `related_issue` + `issue` | 100,050 + 72,664 | linked bug reports |
| `pr_task_type` | 32,702 | what kind of task the PR was |

Why download instead of querying remotely: labelling and training then run
offline in seconds, over and over, instead of re-reading the network each time.

**One table is deliberately not downloaded whole.** `pr_commit_details` has
12,116,310 rows and carries the full text of every code change — gigabytes.
Part 12 explains the one small piece we had to extract from it anyway.

Our PR #500 is one row of `pull_request`: a title, a body of 8,888 characters,
an author, an agent (`Copilot`), a repository id, and an opening timestamp.

---

## Part 3 — Teaching the machine what "sent back" means

A model learns from examples, so somebody has to decide, for each of 361,296
pull requests, whether it was sent back. That decision is called the **label**,
and it is the single most important choice in the project. Get it wrong and
everything downstream measures the wrong thing perfectly.

### What counts as "sent back"?

GitHub gives reviewers a button marked **"Request changes"**. The obvious label
is: did a human press it?

```sql
pr_reviews.state = 'CHANGES_REQUESTED' AND user_type = 'User'
```

That is our **strict label**: **11,580 pull requests.**

Two refinements, both of which change the number:

**Bot reviews never count.** 3,729 of the change requests in this dataset were
filed by bots, not people. An AI reviewer's opinion is this project's *subject*,
not its ground truth — training on it would just teach our model to imitate a
tool that already exists.

**A PR author reviewing their own PR does not count.** Someone pressing
"request changes" on their own work is self-correction, not a maintainer
sending it back. Excluding these removes exactly **one** change request — but,
as Part 4 shows, it removes 7,163 pull requests from the comparison group,
which matters much more.

### The second label, and why it exists

The strict label has a weakness: most projects never press that button. A
maintainer who comments *"can you rename this and add a test?"* and gets a fix
has sent the PR back just as surely, without any formal state change.

So there is a **broad label** too — a human reviewed, and there is evidence the
PR was then revised:

| evidence | PRs |
|---|---|
| formal change request | 11,580 |
| a human's inline comment whose anchor commit moved (the code it pointed at changed) | 14,280 |
| the branch was force-pushed after the first human review | 10,268 |
| **any of the above — the broad label** | **28,588** |

Both labels are reported, always. They disagree, and which one a reader finds
convincing is not something this project gets to decide for them.

> **The broad label is not the one we planned.** The plan was "a human review
> at time *T*, then a commit after *T*." That turned out to be impossible —
> see Part 12, surprise #1. What is above is the honest substitute.

**PR #500's label: sent back.** A human requested changes on it.

---

## Part 4 — Deciding who gets compared to whom

Here is a question with no obvious answer, and the project's base rate moves by
more than 2× depending on how you answer it.

A PR was sent back. Fine, that is a positive example. But what is a *negative*
example? Three candidate answers:

**All 361,296 PRs?** Then "not sent back" includes thousands of PRs nobody ever
looked at. A PR that no human reviewed is not a PR that passed review — it is a
PR with **no recorded outcome**. Counting it as a clean negative is a mistake
this project has already written down elsewhere: reading `bug_6m = 0` as "no
bug" when it actually means "no bug fix found within 183 days".

**Every PR that got any review?** That was the original plan, at 155,758 PRs —
but **100,236 of those were reviewed only by a bot.** Same objection.

**Every PR a human actually reviewed.** This is the one we use.

| pool | count |
|---|---|
| all PRs | 361,296 |
| reviewed by anyone, bots included | 155,758 |
| reviewed by a human | 103,051 |
| …excluding self-reviews → **our population** | **95,888** |

**The base rate is 11,580 / 95,888 = 12.08%.** The project plan said 7.4%; that
figure had been divided by the bot-inclusive pool. Over all 361,296 PRs it
would be 3.21%.

`--population all` trains the other way, and `run.py --both-populations` does
both, so the cost of the choice is visible rather than argued about.

### Cleaning: two kinds of unfinished business

**PRs opened just before the data ends.** The dataset stops on 31 March 2026. A
PR opened on 28 March had three days in which to be sent back; one opened a
year earlier had a year. Counting the recent one as a clean negative is the
same error again. So PRs with fewer than 14 days of observation are dropped:
**12,082 of them, 3.3%.**

**PRs still open.** 4,321 of them. These are *kept*, with the caveat printed on
every run: *"not sent back yet" is not "not sent back"*. Dropping them would
bias the sample toward PRs that resolved quickly.

What remains: **83,806 pull requests**, of which 10,318 were sent back — 12.31%.

---

## Part 5 — What the machine is allowed to know

A **feature** is one fact about a pull request the model may look at. Like a
doctor's checklist — temperature, blood pressure, age — no single one gives the
answer, but together they hint.

We give it **50 facts**, plus the text of the PR itself.

### The villain of this story: leakage

> **A feature may only use information that existed at the moment the PR
> opened.**

This sounds obvious and is the easiest thing in the world to get wrong.

Suppose we fed the model *"number of review comments on this PR."* It would
score almost perfectly — and be completely worthless, because a PR only has
review comments *after* a human reviewed it, which is the thing we are trying
to predict before it happens. We would have built a machine that reads the
answer off the back of the page.

That mistake is called **leakage**, and it is the main reason published
machine-learning results turn out to be fake. Most of the care in this codebase
exists to prevent it. Three whole tables — `pr_reviews`, `pr_review_comments`,
`pr_comments` — never appear as features. They are the label, or they belong to
a different prediction.

### The 50 features, by family

Each name's prefix says what it is allowed to be used for.

**`f_` — fine. A normal fact, genuinely known at PR open.**

*The writing (11 features)* — title length, body length, line count, is the
body empty, does it have a checklist, a code block, a reference to an issue,
does the title start with "WIP", how many links.

*When it opened (4)* — hour of day, day of week, weekend or not, how far into
the dataset's timeline.

*The repository (1)* — is it a fork.

*The author (1)* — how old their GitHub account was that day.

*Linked issues (4)* — how many bug reports the description references, how
detailed they are, how old.

*History (23 — the clever part)* — see below.

**`c_` — category. A label, not a number (3):** which agent, which programming
language, which licence.

**`s_` — suspicious (4):** stars, forks, author followers, author following.
Real, but the dataset recorded them *once* when it was built, not on the day
each PR opened. A repository with 40,000 stars today may have had 200 then, so
the number partly describes the future. Kept because a reviewer really can see
a star count, flagged so they can be dropped with one flag and the result
reported both ways.

**`x_` — excluded. Never given to the model (5):** the size of the PR. Part 12
explains why the most obvious feature imaginable is unusable here.

### How history avoids cheating

The strongest features are about what happened *before*. "In this repository,
what fraction of past pull requests were sent back?"

Compute that naively — over all of a repository's PRs — and that fraction
**includes the PR you are predicting.** You have leaked the answer.

So for each PR we count only pull requests that had **already closed** by the
time it opened. Every PR gets its own personal view of history: a snapshot of
the past as it stood on that exact day. In database terms this is an
`ASOF JOIN` over a running total; in plain terms, *"what did we know about this
repository on the day this PR appeared, and nothing after."*

Three scopes, each computed both over all time and over **the last 90 days
only** — because a lifetime average washes out recent behaviour, and a
maintainer who started reviewing strictly last month would otherwise be
invisible under three years of history:

- this **repository**
- this **agent in this repository**
- this **author**, anywhere

Plus two **smoothed** versions. "0% of 2 prior PRs" and "0% of 200" look
identical otherwise, so each rate is pulled toward the global 12.08% in
proportion to how little evidence stands behind it.

### PR #500's features

| feature | value | median across all PRs |
|---|---|---|
| `f_agent_repo_prior_cr_rate` | **0.365** | 0.004 |
| `f_repo_prior_cr_rate` | **0.365** | 0.009 |
| `f_repo_prior_review_rate` | 0.529 | 0.650 |
| `f_body_chars` | **8,888** | 1,831 |
| `f_repo_prior_prs` | 85 | 36 |
| `s_repo_stars` | 228 | 2,534 |
| `f_linked_issues` | 0 | 0 |
| `c_agent` | Copilot | — |
| `c_language` | Rust | — |

In words: Copilot had already been sent back 36% of the time in this
repository, the repository sends back 36% generally against a typical 1%, and
the description ran to five times the median length. A small project
(228 stars) that pushes back hard.

### And the words

The 50 facts measure the *shape* of the description — how long, has a checklist.
They do not read it. So the text is also fed in directly, as **20,000 TF-IDF
columns**: one per common word or two-word phrase, weighted so that rare,
distinctive words count for more than "the".

Measuring this was worth doing. **Adding the words was worth +0.0125 PR-AUC;
switching from one gradient-boosting library to another was worth +0.006 and
statistically indistinguishable from zero.** What the model is allowed to look
at matters far more than which algorithm looks at it.

---

## Part 6 — The exam rules

Now the model must be tested. The obvious approach is to shuffle all the PRs
and hold back 20% as an exam. **That is wrong here, and understanding why is
worth more than any metric.**

Pull requests inside one repository are not independent. They share
maintainers, coding conventions, a PR template, the same CI. If PR #500 is in
the training set and PR #501 in the exam, the model has effectively seen the
answer — it learned that repository's habits from PR #500's neighbour. The
score comes out excellent and means nothing.

So there are **three exams**, and the model is only as good as its worst:

| exam | the question it answers |
|---|---|
| **by time** | Train on the past, test on the future. Can it work *tomorrow*? |
| **by organisation** | Hold out entire GitHub owners. Does it work on a project it has *never seen*? |
| **by agent** | Remove a whole agent from training, then test only on it. Does it work on a tool that *didn't exist* when we trained? |

Whole *organisations*, not single repositories: two repos under the same owner
share maintainers and house style, so holding out one while training on its
sibling is a milder version of the same leak.

An assertion called `check_disjoint` runs on **every fold** and crashes the run
if anything held out for testing also appears in training. It lives in the code
path rather than in a test file, because a leak here does not break anything —
it just quietly returns a number that is too good.

The time split, which is the main one:

| | PRs | sent back |
|---|---|---|
| train (oldest) | 54,474 | 13.55% |
| validation (middle) | 12,570 | 10.24% |
| **test (newest)** | **16,762** | **9.84% — 1,650 PRs** |

PR #500 opened in March 2026, so it falls in the **test** set. The model never
saw it during training.

---

## Part 7 — Learning: what the model actually is

The model is **gradient-boosted decision trees**. Not a neural network, not a
large language model. The library is **LightGBM** — not XGBoost, though they
are the same family and we measured them against each other (Part 12).

### A decision tree

A flowchart of yes/no questions. Here is the real first tree, pulled out of the
trained model, asking PR #500 its questions:

```
f_agent_repo_90d_cr_rate = 0.3647  > 0.2234   → right
s_author_following       = missing > 264.5    → right
f_body_checklist         = 1       > 0        → right
f_repo_cr_rate_smoothed  = 0.3182  > 0.1524   → right
                                    leaf: +0.6346
```

One tree like that is far too simple to be useful on its own.

### Boosting: a committee that corrects itself

So build many trees, and **train each new one specifically on what the previous
ones got wrong.**

Think of a panel of junior reviewers. The first makes a rough pass. The second
does not re-review everything — they specialise in the cases the first one
botched. The third specialises in what the first two still miss. Add their
votes and the panel beats any member.

That is "boosting". The "gradient" part is just the arithmetic for *which
direction* to nudge the next tree.

### Where a leaf's number comes from

Nothing here is invented. For each PR *i* sitting in a leaf, with $y_i = 1$ if
it was sent back and $p_i$ the probability the model currently gives it:

$$g_i = p_i - y_i \qquad h_i = p_i(1-p_i) \qquad w = \frac{-\sum g_i}{\sum h_i + \lambda}$$

$\sum g_i$ is *"how wrong we currently are here, and in which direction."*
$\lambda$ is a brake that damps leaves holding few PRs.

Worked through for a leaf of 10 training PRs, 6 of them sent back, $\lambda=5$:

| | |
|---|---|
| $\sum g_i$ | $6(0.1355-1) + 4(0.1355) = -4.6450$ |
| $\sum h_i$ | $10 \times 0.1355 \times 0.8645 = 1.1714$ |
| $w$ | $4.6450 / (1.1714 + 5) = +0.7527$ |
| after the learning rate | $0.035 \times 0.7527 = +0.0263$ |

The learning rate of 0.035 means each tree may only nudge. 172 small nudges
beat 10 big ones, because any single tree that leapt to a conclusion would be
fitting noise.

### Adding it all up

$$F = \sum_{t=1}^{T} w_t \qquad\qquad p = \frac{1}{1+e^{-F}}$$

For PR #500, traced through all 132 trees of the illustrative dense-only model:

```
starting point (all PRs)          -2.3504    →   8.7%
... 132 trees of nudges ...
total                             +1.1850
p = 1 / (1 + e^-1.1850)        =   76.58%
```

I verified that walk against LightGBM's own raw score: **both +1.1850 exactly**,
so this is the real computation and not a reconstruction.

**Why log-odds and not percentages:** percentages cannot be added — three
nudges of 30% would exceed 100%. The running total lives on a scale from −∞ to
+∞ where adding is safe, and the sigmoid squeezes it back into 0–1 exactly
once, at the end.

### Which features made up that score

The same +1.1850, split by feature:

| feature | PR #500's value | pushed the score by |
|---|---|---|
| starting point | — | **−2.3504** |
| `f_agent_repo_cr_rate_smoothed` | 0.3182 | **+0.6614** |
| `f_agent_repo_90d_cr_rate` | 0.3647 | **+0.5720** |
| `f_body_chars` | 8,888 | +0.3311 |
| `f_agent_repo_prior_cr_rate` | 0.3647 | +0.3268 |
| `f_repo_90d_cr_rate` | 0.3647 | +0.2892 |
| `f_repo_cr_rate_smoothed` | 0.3182 | +0.2432 |
| `f_body_link_count` | 0 | +0.1783 |
| `f_body_code_fence` | 1 | −0.0633 |
| everything else | — | +0.5880 |
| | | **= +1.1850** |

Three facts did most of the work: this agent's record in this repository, the
repository's record, and the oversized description. One fact pushed *back* — it
had a code block.

### Which features matter in general

Measured by shuffling one feature's values at random and seeing how far the
score falls. A feature whose shuffling costs nothing was contributing nothing,
whatever its name suggests.

| family | damage when shuffled |
|---|---|
| History: this agent in this repo | **+0.0848** |
| History: this repo | +0.0662 |
| The writing | +0.0593 |
| Popularity (`s_`) | +0.0196 |
| Repository | +0.0110 |
| History: this author | +0.0099 |
| Author | +0.0075 |
| **When it opened** | **+0.0004 — nothing** |
| **Linked issues** | **−0.0037 — worse than nothing** |

A single feature — how often this agent has been sent back in this repository
before — is worth more than the next three combined.

Two families earn a mention: **time of day predicts nothing** (the median hour
is 14 for sent-back and clean PRs alike), and **the issue features are noise** —
shuffling them makes the model slightly *better*.

> A tempting conclusion is "delete them, then". We tested that. Removing them
> made the model **slightly worse** (−0.0041). Low importance is not the same
> as harmful: a tree can still use a weak feature for a useful split. This is
> why things get measured rather than reasoned about.

---

## Part 8 — Telling the truth: calibration

There is a difference between **ranking** and **probability**, and almost
everyone conflates them.

A model can be perfect at ordering PRs worst-to-best and still lie about the
numbers — saying "80%" about things that happen 20% of the time. If we show a
maintainer "80%", that had better mean 80%.

So after training there is a correction step called **isotonic regression**:
take the model's raw scores, compare them against what really happened on a
*separate* slice of data, and build a lookup table from "raw score" to "true
probability".

**Fitted on the validation split, never on training data.** Correcting a model
using its own training data is a student grading their own exam — the model is
near-perfect there, so the correction would learn nothing.

For PR #500: raw **76.58%** → corrected to **99%**.

### And why calibration alone is not enough

Imagine a model that gives **every single PR exactly 12.08%**, the true base
rate. It is *perfectly calibrated* — say 12.08% about everything and reality
agrees. It is also *completely useless*, because it ranks nothing.

So "put a realistic percentage on it" is two requirements, not one:

| requirement | question | measured by |
|---|---|---|
| **honest** | when it says 30%, does 30% happen? | ECE, the decile table |
| **informative** | do the percentages *separate* risky from safe? | PR-AUC, recall@k |

A model can pass either alone and be worthless. Ours has to pass both.

---

## Part 9 — The report card

Final model, on the 16,762 test PRs it had never seen (9.84% sent back):

| model | PR-AUC | vs base | ROC-AUC | ECE | rec@20% |
|---|---|---|---|---|---|
| base — knows nothing | 0.0984 | 1.0× | 0.500 | 0.0371 | 21.3% |
| size — the mandated benchmark | 0.1510 | 1.5× | 0.649 | 0.0157 | 35.3% |
| logreg — a straight line | 0.2318 | 2.4× | 0.698 | 0.0134 | 44.8% |
| histgb — the previous model | 0.2567 | 2.6× | 0.742 | 0.0100 | 48.2% |
| **lgbm_words — ours** | **0.2979** | **3.0×** | **0.774** | **0.0061** | **52.9%** |

### What each number means

**Base rate — 9.84%.** How often the thing happens at all. Know this first or
every other number is meaningless.

**PR-AUC — 0.2979.** Walk down the ranked list; at each step ask "of what I
have flagged so far, what share really got sent back?"; average that over all
1,650 real positives. A useless model scores the base rate. Perfect is 1.0.

**Lift — 3.0×.** 0.2979 ÷ 0.0984. This exists because PR-AUC has no fixed
floor — it depends on how rare the event is, so the raw figure is
uninterpretable on its own.

**ROC-AUC — 0.774.** *Pick one sent-back PR and one clean PR at random; this is
the probability the model scores the sent-back one higher.* That is the exact
definition, not an analogy. 0.5 is a coin flip.

The name is historical baggage: "Receiver Operating Characteristic" comes from
WWII radar operators judging whether a blip was an aircraft or a flock of
birds — too sensitive and you scramble fighters at seagulls, too dull and you
miss a bomber. "Area Under the Curve" is what you get by sliding the alarm
threshold across every setting and measuring the area underneath.

*We do not lead with it.* ROC-AUC treats both classes as equally important, but
90% of our PRs are fine and nobody acts on them. A model can look respectable
largely by sorting that harmless pile amongst itself. PR-AUC ignores the pile.

**Never compare ROC-AUC across different tasks.** Prior work on *review effort*
reached 0.933. Our 0.74 is not "worse" — the numbers are not on the same scale
because they are not about the same thing.

**ECE — 0.0061.** Expected Calibration Error: sort into ten equal groups by
score, compare each group's average prediction to what happened, average the
gaps. **0.61 percentage points.**

**recall@20% — 52.9%.** Of the 1,650 PRs really sent back, **873 scored in the
top 3,352.** The flip side: those 3,352 contain 873 real ones, so **precision
is 26%** — three in four flagged PRs are fine.

That 26% is the number that settles the product question. It is genuinely
useful for *"read these first"* and completely unusable for *"block this"*.

### The other two exams

All eight folds, measured. The lift column is what matters: PR-AUC divided by
that fold's own base rate, since each fold has a different one.

| exam | PR-AUC | base rate | lift | rec@20% | beats size? |
|---|---|---|---|---|---|
| **later in time** | 0.2979 | 9.84% | **3.03×** | 52.9% | yes |
| **unseen organisation** | 0.3414 | 11.91% | **2.87×** | 52.6% | yes |
| unseen agent — Cursor | 0.1907 | 5.92% | 3.22× | 51.3% | yes |
| unseen agent — Copilot | 0.3936 | 15.51% | 2.54× | 50.7% | yes |
| unseen agent — Devin | 0.2883 | 11.70% | 2.46× | 51.8% | yes |
| unseen agent — Claude_Code | 0.2114 | 9.52% | 2.22× | 43.7% | yes |
| unseen agent — Google_Jules | 0.2669 | 12.87% | 2.07× | 36.8% | yes |
| unseen agent — OpenAI_Codex | 0.1652 | 8.35% | 1.98× | 43.7% | yes |

**It beats the mandated PR-size benchmark on all eight**, and the leak
assertion passed on every one. Nothing collapses: the weakest fold is still
twice as good as knowing nothing.

Worth reading carefully: the model works on agents it has **never seen during
training**. Trained without a single Cursor pull request, it still sorts Cursor
pull requests at 3.22× the base rate. That is the strongest evidence that it
has learned something about pull requests in general rather than memorising six
agents' habits.

Two honest caveats. Calibration degrades on the held-out-agent folds (ECE 0.036
for Copilot against 0.006 on the time split) — the *ordering* transfers to an
unseen agent but the *probability* drifts, so a new agent would need
recalibrating before its numbers could be shown to anyone. And the weaker folds
are the smaller ones, where there are no error bars yet.

### The comparison we lose, and publish anyway

On the **broad** label, the `size` benchmark **beats us on 6 of 8 folds.**

It is a rigged race and we are the ones carrying weights. Size covers *all* of
a PR's commits, including those pushed after the review, because no commit
dates exist (Part 12). And the broad label is partly defined as "code changed
after the review". So the benchmark is being scored against something it
already contains — it is observing, not predicting — while our model sees only
what was knowable at PR open. `REPORT.md` prints that explanation automatically
rather than letting the table speak for itself.

On the strict label, where the label is a button-press rather than a code
change, our model wins all eight.

---

## Part 10 — Handing the decision over

The model outputs a probability and an ordering. **It does not choose a
threshold, and it must not.** A team doing safety-critical review might act on
everything above 15%; a team drowning in PRs might read only the top twenty a
week. The right cut depends on what a missed problem costs against what a
wasted review costs — which is their business, not ours.

What we owe them is not a threshold but a **table of consequences**, which
`REPORT.md` now prints:

| flag PRs scoring above | PRs flagged | of those, really sent back | share of all sent-back PRs seen |
|---|---|---|---|
| 50% | 151 (0.9%) | 64.2% | 5.9% |
| 40% | 241 (1.4%) | 58.9% | 8.6% |
| 30% | 898 (5.4%) | 40.2% | 21.9% |
| 25% | 1,044 (6.2%) | 39.0% | 24.7% |
| 20% | 2,046 (12.2%) | 31.8% | 39.4% |
| 15% | 3,000 (17.9%) | 27.4% | 49.8% |
| 10% | 5,656 (33.7%) | 20.3% | 69.5% |
| 5% | 9,569 (57.1%) | 15.3% | 88.5% |

The shape of that table is the whole product. At a 50% cut you review 151 PRs
out of 16,762 and **two in three really do need work** — but you see only 5.9%
of the problems. At a 5% cut you see 88.5% of the problems and wade through
9,569 PRs to do it. Neither is right; it depends entirely on what the team is
optimising for.

Read a row as: *flag everything above this, review that many PRs, that share of
them really do get sent back, and you see that share of every PR that gets sent
back.* Lower the threshold to miss less, at the cost of reading more.

A threshold handed over without its consequences is not really a choice.

### One thing the model is not allowed to say

Earlier, the calibration step emitted **exactly 100%** for 5 PRs and **exactly
0%** for 386 — and one of those 386 *was* sent back. Both claims are
indefensible: "0%" tells a reviewer "this cannot happen" about something that
happened. The displayed probability is now clipped to [0.1%, 99%]. Every
clipped PR already shared one value, so the ranking, PR-AUC and ROC-AUC are
untouched — only the honesty of the number changes.

---

## Part 11 — What we still do not know

**The label has never been checked.** Everything above assumes PRs marked "sent
back" really were. Nobody has opened them to see.

`outputs/strict_reviewed/audit_sample.csv` holds **60 pull requests** — 15 from
each of the four outcome types (correctly flagged, wrongly flagged, missed,
correctly cleared), each with a clickable GitHub link and an empty `verdict`
column. Someone has to open them and write `correct`, `borderline` or `wrong`.

This is not a formality. The project's standing rule:

> **A noisy label with a *known* error rate is publishable. A clean-looking
> label with an *unknown* error rate is not.**

That rule exists because the sibling bug-risk work did this audit and found its
labels were only **32% correct** — a number far better discovered before
submission than after.

**No error bars on the small folds.** The headline is solidly real, but one
per-agent fold has just 87 sent-back PRs, and model orderings there are
indistinguishable from noise.

**The model is never saved.** Training fits it, scores the test set, writes the
numbers, and discards it. So it can be demonstrated but not yet run on a new
PR. Three pieces missing: persist the model, add a scoring script, and produce
a per-PR reason.

**The text is read as isolated words.** TF-IDF matches literal tokens, so it
cannot tell that "refactor the auth module" and "restructure login handling"
are the same kind of risky change. Sentence embeddings would.

---

## Part 12 — Seven things the data did not want us to know

Each of these was found by measuring something we had assumed.

**1. AIDev contains no commit timestamps at all.** The plan depended on knowing
*when* each commit was written. `pr_timeline.created_at` is NULL for **every
one** of its 1,722,098 `committed` events and all 379,286 `reviewed` events —
2,101,384 nulls, confirmed against the upstream file's own column statistics.
`pr_commits` and `pr_commit_details` have no date column either. Two things
collapsed: the planned broad label, and any notion of "PR size at open".

**2. So PR size is unusable as a feature.** Size looks like the most obvious
predictor imaginable — big messy PR, more likely sent back. But without commit
dates, "size" means size at the *end* of the PR's life, including the commits
pushed *because* a reviewer asked for changes. A PR is bigger **because** it was
sent back. Hence the `x_` prefix: computed, kept out of every model, and used
only for the benchmark, which is therefore allowed to see more than the
candidate does. A leak-free model that still beats it is the stronger claim.

**3. The base rate was wrong in the plan.** 7.4% came from dividing by a pool
that counted bot-only reviews. It is 12.08%.

**4. Copilot's user record is empty.** Its row in `all_user` exists but
`created_at` and `followers` are NULL — and Copilot wrote 98,384 of the PRs,
which is exactly the 27% of author features that were missing. So *whether the
author features are missing* was a perfect giveaway for "this is Copilot". Not
leakage, since the agent is a legitimate feature anyway, but a tree splitting on
that missingness has really split on the agent. There is now an explicit
`f_author_meta_missing` flag so the effect is visible instead of hidden.

**5. Half the issue links are post-open.** `related_issue` splits 55,514
`body` / 44,536 `timeline`. A `timeline` link is a cross-reference event that
can be added days after the PR opened, so only `body` links can be features.

**6. The algorithm barely matters.** XGBoost 0.2629, LightGBM 0.2631, random
forest 0.2640, our starting model 0.2571 — all statistically indistinguishable
under a paired bootstrap. Meanwhile adding the PR's words was worth +0.0246 and
clearly real. **Where you spend effort matters more than which library you
pick.**

**7. The best-scoring configuration was not adopted.** A bundle of three
changes topped the table at 0.2962. Tested directly against the single change
with real evidence, the bundle came to **+0.0034 [−0.0027, +0.0099]** —
indistinguishable, at 2.7× the training cost, and two of its three components
individually showed nothing. Taking it because it scored highest is exactly the
test-set overfitting the bootstrap exists to prevent. We took the one change
whose confidence interval cleared zero.

---

## Part 13 — Running it

```powershell
cd D:\GP\agent-pr-forecasting\models\rework_risk
uv sync
uv run run.py
```

Four stages in order, each writing its own file so a crash in one does not
discard the work of the previous:

| stage | what it does | writes |
|---|---|---|
| `labels.py` | decides, per PR, whether it was sent back | `data/labels.parquet` |
| `features.py` | computes the 50 facts, and the text | `data/features.parquet`, `data/text.parquet` |
| `train.py` | fits five models, calibrates, predicts | `outputs/*/predictions.parquet` |
| `evaluate.py` | the report, the threshold table, the audit sheet | `outputs/*/REPORT.md` |

The finished report is `outputs/strict_reviewed/REPORT.md`.

To see the evidence behind any claim in this document:

```powershell
uv run experiments/trace_one_pr.py        # one PR's score, step by step
uv run experiments/explain_model.py       # features, importances, real trees
uv run experiments/tune_hyperparams.py    # which settings, with error bars
uv run experiments/choose_algorithm.py    # XGBoost vs LightGBM vs the rest
```
