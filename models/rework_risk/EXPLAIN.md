# The rework-risk model, explained simply

No jargon without a definition. Read top to bottom.

---

## 1. What problem are we solving?

An AI agent (Copilot, Claude Code, Codex…) writes some code and opens a pull
request. A human maintainer looks at it and does one of two things:

- **accepts it** — fine, merge it; or
- **sends it back** — "no, change this first."

Our job: **the moment the PR opens, guess whether it will get sent back.**

Why that's useful: a busy maintainer has 100 agent PRs waiting and time for 20.
If we can tell them *which* 20 are most likely to need work, they spend their
attention where it matters.

### The teaching-assistant analogy

You're a TA. 100 students hand in homework. You only have time to grade 20
carefully. Some assignments have mistakes, most are fine.

- **Pick 20 at random** → you find about 20% of the bad ones.
- **Pick the 20 our model flags** → you find **48.7%** of the bad ones.

That is the whole product, in one sentence. Not magic, not an oracle — a
better-than-random ordering of a long queue.

### The goal, stated precisely

> **Given a pull request at the moment it opens, estimate the probability that
> a human will send it back for changes — so that limited human review time
> goes where it is most likely to be needed.**

Three things are deliberately *not* the goal:

- **Not** deciding whether to merge. The system never approves, blocks or
  merges anything.
- **Not** writing review comments or fixing the code. That's what the AI
  reviewers already in the dataset do; we are not competing with them.
- **Not** judging the agent. "Copilot is worse than Codex" is a different
  question and needs a different experiment.

It **triages and explains.** The human still decides. Every claim it makes has
to be traceable to a real outcome that really happened in the data.

### What should come out of it

Three layers, in order of how finished they are:

**1. A number per PR — a calibrated probability.** "This PR has a 31% chance of
being sent back." Calibrated means the number is honest (section 5): across all
the PRs we call 31%, about 31% really do get sent back. A score that only
*ranks* correctly isn't enough, because a maintainer shown "80%" will act as if
it means 80%.

**2. A ranked queue — this is what a maintainer actually uses.** Nobody reads
probabilities one at a time. They open a list of 100 open agent PRs sorted
riskiest-first, and work down it as far as their day allows. The number from
layer 1 is the sort key; the ranking is the product.

**3. A short reason per PR — not built yet.** "Flagged because: this repo sends
back 34% of PRs, the description is empty, and no issue is linked." The project
promises to *explain*, not just score, so this layer is required rather than
nice-to-have. It depends on the feature-importance work in section 8.

### What it must never output

A yes/no verdict. There is no threshold in this model that says "reject this
PR," and adding one would turn a triage aid into an automated gatekeeper — the
one thing the project explicitly rules out. The output is an ordering and a
probability. The decision stays with the person.

### What it outputs *today*, honestly

Right now the pipeline produces `outputs/strict_reviewed/predictions.parquet`:
one row per *historical* PR in the test set, with the probability each model
gave it and what actually happened.

That is an **evaluation** output. It exists to prove the model works, and it
does that.

But it is **not yet usable on a new PR**, because `train.py` throws the fitted
model away when it finishes — nothing is saved to disk. So today we can
demonstrate the model, and we cannot yet run it. Closing that gap needs three
small pieces: save the trained model, add a script that takes a PR id and
returns a probability, and add layer 3 above. None of it is hard; none of it is
written. See section 8.

---

## 2. What is a "feature"?

A **feature** is one fact about the PR that the model is allowed to look at.
Think of a doctor's checklist: age, temperature, blood pressure. Each number
is a feature. None of them alone tells you the diagnosis; together they hint.

Ours are things like:

- How long is the PR title? (`f_title_chars`)
- Is the description empty? (`f_body_empty`)
- Which agent wrote it? (`c_agent`)
- In this repository, what fraction of past PRs got sent back?
  (`f_repo_prior_cr_rate`)

We have **39 features**. That's it — 39 numbers per PR.

### The one rule that matters more than everything else

> **The model may only use facts that existed at the moment the PR opened.**

This sounds obvious and is the easiest thing in the world to get wrong.

Suppose we fed it "number of review comments on this PR." The model would
score ~99% accuracy and be **completely worthless**, because a PR only has
review comments *after* a human reviewed it — which is the thing we're trying
to predict before it happens. We'd have built a machine that reads the answer
off the back of the page.

This mistake is called **leakage**. It is the main reason published ML results
turn out to be fake. Most of the care in this code is spent preventing it.

---

## 3. The four kinds of features (what the prefixes mean)

Every feature's name starts with a letter that says what it's *allowed* to be
used for. The code picks columns by that prefix, so a feature can be made
off-limits just by renaming it.

| prefix | count | plain meaning |
|---|---|---|
| `f_` | 32 | **Fine.** A normal fact, truly known when the PR opened. |
| `c_` | 3 | **Category.** A label, not a number: which agent, which programming language, which licence. |
| `s_` | 4 | **Suspicious.** Real, but slightly tainted — see below. |
| `x_` | 5 | **eXcluded.** Never given to the model at all. |

### Why `s_` is "suspicious"

These are: repository stars, repository forks, author followers, author
following.

The problem: the dataset recorded them *once*, when it was built — not on the
day each PR opened. So a repo that has 40,000 stars today might have had 200
stars when the PR we're scoring was created. The number partly describes the
**future**.

It's not terrible (star counts move slowly, and a reviewer really can see them),
so we keep them — but we tag them, and we can re-run the whole thing without
them with one command to prove they weren't doing the heavy lifting.

### Why `x_` is excluded

`x_` is the size of the PR: how many commits, how many lines added and deleted.

You'd think size would be the most obvious feature of all. Big messy PR → more
likely to be sent back. Here's the trap:

> We cannot tell *when* each commit was written.

The AIDev dataset has no commit dates anywhere. So "size" means **the size of
the PR at the end of its life**, including the commits the author pushed
*because* the reviewer asked for changes.

Using it would be leakage: a PR that got sent back is bigger **because** it got
sent back. So the `x_` columns are kept out of the model entirely, and used for
one thing only — the comparison in section 6.

---

## 4. What the features actually describe

Grouped by subject rather than by prefix:

**The writing (11 features)** — title length, body length, line count, is the
body empty, does it have a checklist, a code block, a link to an issue, does
the title start with "WIP".

*Note: we measure the shape of the text, we do not read the words.* The model
knows the body is 1,400 characters with a checklist. It has no idea what it
says. (This is improvement #1 in section 7.)

**When it opened (4)** — hour of day, day of week, weekend or not, how far into
the dataset's timeline.

**The repository (4)** — programming language, licence, is it a fork, and
whether it's popular (the `s_` ones).

**The author (1)** — how old the author's GitHub account was on that day.

**Linked issues (4)** — does the PR reference a bug report, how long the issue
had been open, how detailed it is.

**History — the clever part (11)** — in this repository, how many PRs had
already closed, how many were merged, how many were reviewed, how many were
sent back, and how long they took. The same three questions again for *this
agent in this repository*, and for *this author anywhere*.

### How history avoids cheating

Imagine computing "this repo sends back 30% of its PRs." If you compute it over
*all* the repo's PRs, that 30% **includes the PR you're predicting**. You've
leaked the answer.

So instead, for each PR we only count PRs that had **already finished** by the
time it opened. Every PR gets its own personal, slightly different view of
history — a snapshot of the past as it stood on that exact day.

In database terms this is an `ASOF JOIN`. In plain terms: *"what did we know
about this repo on the day this PR appeared, and nothing after."*

---

## 5. What the model is

The model is called **gradient-boosted decision trees**
(`HistGradientBoostingClassifier` from scikit-learn). Not a neural network, not
an LLM. Here's how it works.

### A decision tree

A flowchart of yes/no questions:

```
Is the PR body empty?
├── yes → has this repo sent back >20% of past PRs?
│         ├── yes → risky
│         └── no  → probably fine
└── no  → is the title shorter than 20 characters?
          ├── yes → slightly risky
          └── no  → probably fine
```

One tree like this is weak — too simple to capture reality.

### Boosting: a committee that corrects itself

Build 400 trees, but **each new tree is trained specifically on what the
previous ones got wrong.**

The analogy: a panel of junior reviewers. The first makes a rough guess. The
second doesn't re-review everything — they specialise in the cases the first
one botched. The third specialises in what the first two still miss. Add their
votes together and the panel becomes far better than any member.

That's "gradient boosting." The "gradient" part is just the maths for "which
direction do I nudge the next tree."

### Why this model and not something fancier

1. **It handles missing data properly.** Some features are genuinely unknown —
   a brand-new repository has no history. This model treats "unknown" as its
   own meaningful answer. Most models force you to invent a fake number like 0,
   which is a lie: "no history" is not "a history of zero."
2. **It handles categories.** 195 programming languages stay as one column.
3. **It's small and fast.** Trains in 4 seconds on a laptop with 7.7 GB of RAM.

### The three other models we also build

We always fit four things, because a number alone means nothing:

| name | what it does | why |
|---|---|---|
| `base` | predicts the same average for every PR | the "I know nothing" reference |
| `size` | uses only PR size | the benchmark we must beat |
| `logreg` | a simple straight-line model, all 39 features | proves the complicated model earns its complexity |
| `histgb` | the committee of 400 trees | **our actual model** |

If `histgb` can't beat `logreg`, we should ship `logreg` — it's simpler and
easier to explain. (It can, so we don't.)

### Calibration — the last step, and people skip it

There's a difference between **ranking** and **probability**.

A model can be perfect at ordering PRs worst-to-best, and still be a liar about
numbers — saying "80% chance" about things that actually happen 20% of the time.
If we show a maintainer "80%", that had better mean 80%.

So after training we run a correction called **isotonic regression**: take the
model's raw scores, compare them against what really happened on a *separate*
chunk of data, and build a translation table from "raw score" to "true
probability."

Crucially this is done on data the model never trained on. Correcting it using
its own training data would be like a student grading their own exam.

It works. Sorted into ten groups by predicted risk:

| group | we predicted | what really happened |
|---|---|---|
| lowest risk | 1.2% | 1.6% |
| middle | 7.1% | 7.9% |
| highest risk | 32.9% | 29.9% |

Close on every row. When this model says 30%, it means about 30%.

---

## 6. How we check whether it's any good

### First: how do you even split the data?

The naive approach is to shuffle all the PRs and hold back 20% for testing.
**This is wrong here**, and it's worth understanding why.

PRs inside one repository are not independent. They share maintainers, coding
conventions, a PR template, the same CI. If PR #500 is in training and PR #501
is in testing, the model has effectively seen the answer — it learned that
repo's habits from its neighbour. The score comes out great and means nothing.

So we test three different ways, and the model is only as good as its **worst**
result:

| split | question it answers |
|---|---|
| **by time** | train on the past, test on the future — can it work tomorrow? |
| **by organisation** | hold out entire GitHub owners — does it work on a project it has never seen? |
| **by agent** | hold out a whole agent, e.g. train without any Copilot PRs and then test only on Copilot — does it work on a tool that didn't exist when we trained? |

We also hold out whole *organisations* rather than single repositories, because
two repos under the same owner share maintainers and house style.

There's an automatic assertion (`check_disjoint`) that crashes the run if
anything held out for testing also appears in training. It's a safety rail, not
a test file, so it runs every single time.

### The scores, and what each one is for

**Base rate** — how often the thing happens at all. In our test set, 9.84% of
PRs got sent back. Always know this number first, or every other number is
meaningless.

**PR-AUC** — our headline. Roughly: "when the model says risky, how often is it
right, averaged over every possible cut-off." Perfect = 1.0. Useless = the base
rate (0.0984 here). We got **0.2571**, which is **2.6× better than useless.**

Why this one instead of accuracy? Because 90% of PRs are *not* sent back, so a
model that says "never sent back" to everything scores 90% accuracy and is
worthless. Accuracy is a trap with rare events.

**recall@20%** — the TA question. Check the top 20% the model flags; what share
of the genuinely bad ones did you catch? **48.7%** (random would give 21.3%).
This is the number to put in a presentation, because a human can feel it.

**ROC-AUC** — 0.7401. Standard in papers, so we report it, but it's less
informative than PR-AUC when positives are rare.

**Brier score and ECE** — do the probabilities tell the truth? ECE 0.0104 means
"when we say X%, reality is about X%, off by around 1 point."

### The results

Test set: 16,762 PRs, 9.84% of them sent back.

| model | PR-AUC | vs useless | caught in top 20% |
|---|---|---|---|
| `base` (knows nothing) | 0.0984 | 1.0× | 21.3% |
| `size` (the benchmark) | 0.1510 | 1.5× | 35.3% |
| `logreg` (simple) | 0.2103 | 2.1× | 43.1% |
| **`histgb` (ours)** | **0.2571** | **2.6×** | **48.7%** |

And on the harder tests: unseen organisation **2.5×**, and every held-out agent
between **1.7× and 3.1×**. It did not collapse on any of them, which is the
real finding — it isn't just memorising specific repositories.

### The honest part: a comparison we lose

We have a second, broader definition of "sent back" (details in `README.md`).
On that one, the `size` benchmark **beats us** on 6 of 8 tests.

That looks bad. Here's what's actually happening, and it's worth understanding
because it's a nice example of a subtle evaluation bug.

Remember `x_` size includes commits pushed *after* the review. And the broad
label is partly defined as "code changed after the review." So the size
benchmark is being asked to predict a thing that it partly **contains**. It's
not predicting; it's observing. Meanwhile our model is restricted to what was
knowable at PR open.

It's a rigged race, and we're the one running with weights on. We report it
anyway, with the explanation printed automatically in the report, because
hiding it would be worse. The clean comparison needs commit dates — which means
it needs the mined git history from the `mining/` part of the project.

---

## 7. How to make it better

In order of how much improvement per unit of effort.

**1. Actually read the text.** Right now we measure the description's *shape*
(how long, has a checklist) but never its *content*. For a label that is
literally "a human objected," what the PR says should matter enormously. Feed
the words in (TF-IDF, or sentence embeddings). **Biggest expected win.**

**2. Make history recent instead of lifetime.** `f_repo_prior_cr_rate`
currently averages a repository's *entire* past. If a maintainer started being
strict last month, that's invisible under years of history. Add 30-day and
90-day versions. The machinery already exists — it's a window change. **Cheap,
probably a real gain.**

**3. Handle thin history honestly.** "This agent was sent back 0% of the time
in this repo" is a very different statement if it's 0 out of 2 versus 0 out of
200. Right now they look identical. Pull small samples toward the global
average, and give the model the sample size as its own feature.

**4. Fix a quirk around Copilot.** Copilot's author record in the dataset is
empty, so three author features are missing for exactly its 98,384 PRs. That
means "these features are missing" is a perfect giveaway that it's Copilot.
Harmless (we already tell the model the agent) but confusing to interpret.
Either drop those three or add an explicit "author info missing" flag.

**5. File paths — blocked, worth knowing why.** Which files and folders a PR
touches is known to predict review outcomes well. We have the data, but we
can't tell which files were touched *before* the review versus after — same
missing-commit-dates problem as size. So it's unusable here. It *is* usable for
the "escape risk" target, where predicting at merge time makes later
information fair game.

**6. Smaller things.** Tune the settings (they're hand-picked, never searched).
Combine `logreg` and `histgb`, since they win on different tests. Weight recent
PRs more heavily.

---

## 8. What is still missing

Four gaps. Being clear about these is what separates a real result from a
claim.

**Nothing is saved, so the model can't be used yet.** `train.py` fits the
model, scores the test set, writes the numbers, and then discards the model.
There is no file on disk holding a trained model and no way to ask "what about
*this* PR?" The pipeline can currently prove the idea works but cannot serve
it. Three missing pieces: persist the fitted model, add a scoring script, and
produce the per-PR reasons described in section 1.

**No error bars.** Every number above is a single estimate with no "± how
much." The headline (0.2571 vs 0.1510, measured on 1,650 sent-back PRs) is
almost certainly a genuine difference. But the per-agent numbers include one
test with only 87 sent-back PRs, and there `logreg` scoring above `histgb` may
be pure noise. We should not interpret those orderings until we compute
confidence intervals (bootstrap).

**No feature importance.** We don't yet know *which* features are doing the
work. This is a chapter the thesis needs: "the signal comes mostly from
repository history, and barely at all from time of day." The tool for it
(permutation importance, or re-running with feature groups removed) isn't
written yet.

**The hand audit — the blocking one.** Everything above assumes our *label* is
correct, i.e. that the PRs we marked "sent back" really were. Nobody has
checked. The code writes a worksheet at
`outputs/strict_reviewed/audit_sample.csv`: 60 PRs, 15 from each of the four
outcome types (correctly flagged, wrongly flagged, missed, correctly cleared),
each with a clickable GitHub link and an empty `verdict` column.

Someone has to open those 60 PRs and write `correct`, `borderline` or `wrong`.

This matters because the project's own standing rule is: **a noisy label with a
*known* error rate is publishable; a clean-looking label with an *unknown*
error rate is not.** This is also exactly how the bug-risk part of the project
found its labels were only 32% correct — a number that would have been
embarrassing to discover after submission instead of before.

It needs human judgement on real pull requests, so it's the one piece that
can't be automated.

---

## 9. Running it yourself

```powershell
cd D:\GP\agent-pr-forecasting\models
uv run rework_risk/run.py
```

That does all four stages in order: build the labels, build the features,
train, evaluate. Each stage writes its own file, so a crash in training doesn't
throw away the labelling work.

| file | what it does |
|---|---|
| `labels.py` | decides, for each PR, whether it got sent back |
| `features.py` | computes the 39 facts per PR |
| `train.py` | fits the four models, calibrates, predicts |
| `evaluate.py` | writes `REPORT.md` and the audit worksheet |

The finished report lands at `outputs/strict_reviewed/REPORT.md`.
