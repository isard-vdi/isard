// apiv4 returns both '…Z' and '…+0000' (no colon), which `new Date` rejects.
export function parseApiDate(input: string | Date): Date {
  if (input instanceof Date) return input
  const s = input
    .trim()
    .replace(' ', 'T')
    .replace(/([+-]\d{2})(\d{2})$/, '$1:$2')
  return new Date(s)
}

const pad2 = (n: number) => String(n).padStart(2, '0')

export function formatAsDate(input: string | Date): string {
  const d = parseApiDate(input)
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
}

export function formatAsTime(input: string | Date): string {
  const d = parseApiDate(input)
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}
