# Voice reference — CRM follow-ups

**This file is the single biggest lever on draft quality.** The model imitates
what is here. Ten real examples beat any amount of prompt instruction.

## How to fill this in

Paste **10 follow-ups you or Fabiana actually sent** — verbatim, including the
bits that feel clumsy. Do not clean them up; the imperfections are the voice.
Pick ones that got replies. Strip only client names and figures you would not
want in a config file.

Delete every `PASTE A REAL FOLLOW-UP HERE` line as you go — `run.sh` refuses to
start while any remain, which is deliberate.

---

## What the model should copy

Fill these in after pasting the examples, in one line each — they are what the
model checks itself against.

- **Greeting:** _e.g. first name only, no "Hi there"_
- **Sign-off:** _e.g. "Obrigada, Fabiana" / "Best, F"_
- **Sentence length:** _short and clipped, or longer and warm?_
- **Directness of the ask:** _"Can you confirm by Thursday?" vs "Whenever suits"_
- **Portuguese/English mix:** _does she switch for Brazilian contacts?_
- **Contractions:** _"I'll" or "I will"?_

## Hard rules (already enforced by `followups.py lint`)

- Max 3 sentences.
- Exactly one concrete ask, ending in a question mark.
- Reference the specific last exchange.
- Banned: "just circling back", "touching base", "hope you're well",
  "per my last email" — full list in `stages.json`.

---

## Examples

### 1
```
PASTE A REAL FOLLOW-UP HERE
```

### 2
```
PASTE A REAL FOLLOW-UP HERE
```

### 3
```
PASTE A REAL FOLLOW-UP HERE
```

### 4
```
PASTE A REAL FOLLOW-UP HERE
```

### 5
```
PASTE A REAL FOLLOW-UP HERE
```

### 6
```
PASTE A REAL FOLLOW-UP HERE
```

### 7
```
PASTE A REAL FOLLOW-UP HERE
```

### 8
```
PASTE A REAL FOLLOW-UP HERE
```

### 9
```
PASTE A REAL FOLLOW-UP HERE
```

### 10
```
PASTE A REAL FOLLOW-UP HERE
```

---

## Shape reference

Illustrative only — showing the *shape* the examples above should have, not a
template to copy. Replace this section once the real examples are in.

> Ana — you mentioned the ops lead wanted to sanity-check the headcount before
> you signed off on pricing. Did that land, or would a revised version at two
> sites be easier to get through?

Three moves: name, the specific thing they last said, one answerable question.
No preamble, no apology for writing, no "just".
