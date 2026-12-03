// apiv4 returns both '…Z' and '…+0000' (no colon), which `new Date` rejects.
export function parseApiDate(input: string | Date): Date {
  if (input instanceof Date) return input
  const s = input
    .trim()
    .replace(' ', 'T')
    .replace(/([+-]\d{2})(\d{2})$/, '$1:$2')
  return new Date(s)
}
