SELECT
  COUNTIF(Seg_SPZ NOT IN (0, 1) OR Seg_SPZ IS NULL) AS violations
FROM `reporting-446813.marketing_analytics.gads_mcc`

