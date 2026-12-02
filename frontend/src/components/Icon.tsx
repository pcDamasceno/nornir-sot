const paths = {
  start: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  run: 'M12 5v14 M5 12h14',
  runs: 'M3 11a9 9 0 1 1 2.5 7 M3 5v6h6 M12 7v5l3 2',
  settings: 'M4 6h5m5 0h6M4 12h10m5 0h1M4 18h2m5 0h9 M9 3v6m5 0v6m-8 0v6',
  secrets: 'M15 3a6 6 0 0 0-5.7 8L3 17.3V21h4v-3h3v-2l2.1-2.1A6 6 0 1 0 15 3z M16.5 6.5h.01',
  network: 'M9 3h6v5H9z M3 16h6v5H3z M15 16h6v5h-6z M12 8v4 M6 16v-4h12v4',
  arrow: 'M4 12h15m-6-6 6 6-6 6',
  chevron: 'm9 5 7 7-7 7',
  book: 'M12 6C9 4 5 4 2 5v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-3-1-7-1-10 1z M12 6v14',
}

export function Icon({ name }: { name: keyof typeof paths }) {
  return (
    <svg className="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={paths[name]} />
    </svg>
  )
}
