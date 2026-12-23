export function formatDate(isoDate: string): string {
  return isoDate.split("-").reverse().join(".");
}
