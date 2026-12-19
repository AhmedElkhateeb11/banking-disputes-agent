# Human test results

`summary.json` is written by `uv run python -m scripts.human.score` from the files in this folder.

**Page 1, disputes by hand:** P1, P2 and P5, 20 disputes each. P1 told the organiser that they used no AI assistant here. We asked because of their page 3 answers, and we cannot verify it. The share solved is 60% with or without P1.

**Page 3, rating explanations:** one valid rater, P5, so there is no agreement score. `excluded/ratings_P1.json` is left out. The page forbids AI assistants, and eight of P1's notes look written by one: they are long and polished, unlike the later ones, and one describes another case. With that file included, kappa was 0.41 for facts and 0.13 for policy, below our target of 0.6. P5 also rated 11 of the 40 explanations in under 20 seconds.

**Page 4, rating explanations, round two:** waiting for P1 and P5.

**Page 2, workbench:** no sessions yet.
