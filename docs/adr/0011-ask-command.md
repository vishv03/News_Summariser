# 0011. The `ask` command: search by section, cited answers from the archive only

- **Status:** Accepted
- **Date:** 2027-01-02

## Context
[ADR 0010](0010-story-archive-and-chroma.md) keeps every posted story in `data/archive/` and chose
Chroma to search it. This ADR decides how `ask` finds stories, writes answers, and stays honest and
inside the budget.

The constraints:
- The embedding model reads at most 128 tokens. A full write-up is an estimated 290.
- Digests cost $0.12 a day on average (4 December to 2 January), or about $3.72 in a 31-day month.
  That leaves about $0.28 under the $4 cap.
- `ask` runs on a person's computer, so its spend never reaches the `state.db` the bot checks.
- 22 of the 38 outlets are judged on their stance toward a government, not on a left/right scale.

## Options considered
### How stories are split for search
#### By section (chosen)
- ✅ Headline and facts, each side's framing, and what differs can all be searched.
- ❌ About 5 pieces per story, which must be grouped back into stories.

#### Headline and facts only
- ✅ One piece per story.
- ❌ Framing, the point of this project, can't be searched.

### Which model answers
Assuming about 7,000 tokens in and 800 out per question, at the prices on 2027-01-02:

#### Claude Haiku 5.5 (chosen)
- ✅ About $0.001 a question, so the test questions can be rerun after every change.
- ❌ May miss finer points when comparing several stories.

#### Claude Sonnet 5.6
- ✅ Stronger at comparing stories.
- ❌ About $0.02 a question: 30 questions would cost more than double what is spare in a month.

### How answers cite
#### The API's built-in citations (chosen)
- ✅ Each citation points to a block we sent, so it leads back to one section of one story.
- ❌ Can't be combined with structured outputs, so `ask` can't share `ai.ask`.

#### Numbered markers written by the model
- ✅ Works with any provider.
- ❌ A real number can sit on the wrong claim, and a check that the number exists won't notice.

### When the archive has no answer
#### Say so (chosen)
- ✅ Everything in an answer can be traced to a story.
- ❌ Early on, many questions will get no answer.

#### Add the model's own knowledge, labelled
- ✅ More helpful.
- ❌ Nothing to check it against, and the model's own slant could come in.

### Who writes the test questions
#### Claude drafts, the owner edits (chosen)
- ✅ Quicker.
- ❌ Drafts tend to reuse the archive's wording, which makes search look better than it is.

#### The owner writes them
- ✅ Real wording, so a fairer score.
- ❌ Takes more of the owner's time.

## Decision
- **Search:** each story is indexed as separate pieces: headline + facts, headline + each side's
  framing, and headline + what differs. A headline-only story is indexed by its outlets' headlines.
  Matching pieces are grouped into stories, and the top 5 whole stories go to the model.
- **Answers:** `claude-haiku-5-5`, set in `config/settings.yaml`, with the prompt in `prompts/ask.md`.
- **Citations:** each section is one content block. A citation is shown as the story's headline, date
  and section, with links to its articles.
- **Archive only:** if the stories don't answer the question, the reply is "The archive doesn't cover
  this.", followed by the closest stories.
- **Outlet details** (name, side, country, region) come from `sources.yaml`, not from the model.
- **State media:** code marks every state outlet an answer names or links to with 🏛. The prompt tells
  the model not to mention ownership.
- **Spending:** `ask` gets $0.10 a month and the bot's cap drops to $3.90, so the total stays at $4.
  `ask` logs its calls in its own gitignored `data/ask.db`, and refuses to call the API once its
  limit is reached.
- **Test questions:** about 30, once the archive has about 3 weeks of stories:
  - 10 on what happened, 10 on how a side framed it, 4 on stories that developed, and 6 on things
    that aren't in the archive;
  - scored on whether the right story is in the top 5, and whether the 6 are turned down;
  - used to compare splitting by section with headline + facts only. Results are described as coming
    from AI-drafted, human-edited questions.

## Consequences
- $0.10 covers about 90 questions, or 3 runs of the test questions.
- The bot has less room: a costly month is more likely to end with a headline-only day.
- Comparing Haiku with Sonnet costs about $0.65 a run and needs separate approval.
- The limit is per computer: each person who runs `ask` uses their own API key and their own $0.10.
- Questions about a date alone ("what happened last Tuesday?") will often fail, because search
  matches meaning, not dates.
- Chroma 1.5.9 brings 51 new packages, including the Kubernetes client and gRPC, into the optional
  `ask` install. The daily workflow doesn't install them.

## Revisit if
- Fewer than 8 in 10 answerable test questions have the right story in the top 5.
- Section search does no better than headline + facts: use the simpler one.
- Answers turn down questions the archive does cover, or answer ones it doesn't.
- The bot posts a headline-only day because of its lower cap.
