SELECT
  COUNTIF(m_clicks < 0)
  + COUNTIF(m_impressions < 0)
  + COUNTIF(m_conversions < 0)
  + COUNTIF(m_conversions_value < 0)
  + COUNTIF(m_cost_micros < 0) AS violations
FROM `reporting-446813.marketing_analytics.gads_mcc`

