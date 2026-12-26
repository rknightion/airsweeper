# Maintainer runs

tracker: github
landing: pr
gate: just check
ci-required: ci-success
ci-budget: 10m
guarded-paths: .github/workflows/**, src/airsweeper/harvest/**, src/airsweeper/listen/**, src/airsweeper/schema.sql, src/airsweeper/catalogue.py

Run the narrowest relevant check locally. CI runs the full gate on each head.
Changes to guarded paths need a review verdict on the exact head before auto-merge.
