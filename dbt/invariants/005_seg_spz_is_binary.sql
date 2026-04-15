SELECT
  COUNTIF(Seg_is_SPZ NOT IN ('SPZ', '-') OR Seg_is_SPZ IS NULL) AS violations
FROM `reporting-446813.marketing_analytics.gads_mcc`

