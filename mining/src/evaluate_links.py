"""Score the label links against the hand verdicts (run after build_labels.py).

A hand verdict judges one (agent PR, fix commit) pair. A pair counts toward the labels when any of its links survives the
rules. Prints precision (correct / judged, borderline counted as not correct) for the v4.4 rules and the current rules,
and which rule dropped each judged pair.
"""
import duckdb
import os
from pathlib import Path

# data/, logs/ and results/ are relative to the PROJECT ROOT, not the caller's
# cwd: these scripts live in src/ but their paths do not. Without this, running
# them from inside src/ would silently create a second, empty src/data/ tree.
os.chdir(Path(__file__).resolve().parents[1])

duckdb.sql("""
CREATE TABLE pairs AS
SELECT v.verdict, v.full_name, v.pr_id, v.fix_sha,
       bool_or(a.dropped_by_v44 IS NULL) AS kept_v44, bool_or(a.dropped_by IS NULL) AS kept,
       string_agg(DISTINCT a.dropped_by, ',') AS dropped_by
FROM 'results/hand_verdicts.csv' v JOIN 'data/labels/link_audit.parquet' a
  ON a.pr_id = v.pr_id AND a.fix_sha = v.fix_sha
GROUP BY ALL
""")
print(duckdb.sql("SELECT COUNT(*) AS judged_pairs_found FROM pairs"))
print(duckdb.sql("""
SELECT rules, COUNT(*) FILTER (verdict = 'correct') AS correct, COUNT(*) FILTER (verdict = 'borderline') AS borderline,
       COUNT(*) FILTER (verdict = 'wrong') AS wrong,
       ROUND(COUNT(*) FILTER (verdict = 'correct') / COUNT(*), 3) AS precision
FROM (SELECT 'v4.4' AS rules, verdict FROM pairs WHERE kept_v44
      UNION ALL SELECT 'current', verdict FROM pairs WHERE kept)
GROUP BY ALL ORDER BY rules DESC
"""))
print("Confusion matrix (hand verdict = truth; correct = positive, wrong = negative, borderline left out).")
print("FN only counts real bug links the rules dropped: bugs SZZ never linked are not in the hand verdicts.")
print(duckdb.sql("""
WITH c AS (SELECT rules, COUNT(*) FILTER (k AND verdict = 'correct') AS TP, COUNT(*) FILTER (k AND verdict = 'wrong') AS FP,
                  COUNT(*) FILTER (NOT k AND verdict = 'correct') AS FN, COUNT(*) FILTER (NOT k AND verdict = 'wrong') AS TN
           FROM (SELECT 'v4.4' AS rules, kept_v44 AS k, verdict FROM pairs UNION ALL SELECT 'current', kept, verdict FROM pairs)
           GROUP BY ALL)
SELECT rules, TP, FP, FN, TN, ROUND(TP / (TP + FP), 3) AS precision, ROUND(TP / (TP + FN), 3) AS recall,
       ROUND((TP + TN) / (TP + FP + FN + TN), 3) AS accuracy, ROUND(2 * TP / (2 * TP + FP + FN), 3) AS f1
FROM c ORDER BY rules DESC
"""))
print("Judged pairs the current rules drop (but v4.4 kept):")
print(duckdb.sql("""
SELECT dropped_by, COUNT(*) FILTER (verdict = 'correct') AS correct, COUNT(*) FILTER (verdict = 'borderline') AS borderline,
       COUNT(*) FILTER (verdict = 'wrong') AS wrong
FROM pairs WHERE kept_v44 AND NOT kept GROUP BY ALL ORDER BY wrong DESC
"""))
