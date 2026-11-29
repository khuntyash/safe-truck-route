// Small number formatting helpers shared by the map popup and the heatmap tooltip.

/** 12.345 with 1 decimal -> "12.3". A missing value (null) -> "–". */
export function formatValue(value: number | null, decimals: number): string {
  return value === null ? '–' : value.toFixed(decimals)
}
