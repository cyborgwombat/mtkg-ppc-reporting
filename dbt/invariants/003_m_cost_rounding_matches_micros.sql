SELECT
  COUNTIF(m_cost != ROUND(m_cost_micros / 1e6, 2)) AS violations
FROM `reporting-446813.marketing_analytics.gads_mcc`

