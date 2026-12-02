/** An isometric network of switches linked to a central rack. */
export function NetworkIllustration() {
  return (
    <svg className="network-art" viewBox="0 0 460 240" fill="none" aria-hidden="true">
      <defs>
        <pattern id="grid" width="48" height="24" patternUnits="userSpaceOnUse">
          <path d="m0 0 48 24m0-24L0 24" stroke="#7199aa" strokeOpacity=".17" strokeWidth=".7" />
        </pattern>
        <g id="switch">
          <path d="m0 0 47-24L94 0 47 24Z" fill="#466a81" stroke="#8baabd" />
          <path d="m0 0 47 24v13L0 13Z" fill="#213e55" stroke="#7898ac" />
          <path d="M47 24 94 0v13L47 37Z" fill="#193246" stroke="#7898ac" />
          <path d="m7 9 3 1.5m4 .5 3 1.5m4 .5 3 1.5" stroke="#84f4d0" strokeWidth="2.1" />
          <path d="m56 23 25-12m-25 16 25-12" stroke="#58788c" />
        </g>
      </defs>
      <rect width="460" height="240" fill="url(#grid)" />
      <g strokeLinejoin="round">
        <path d="m49 150 56 28 114-57 89 45 74-37 M222 120l75-38" stroke="#4f998e" strokeWidth="6" opacity=".18" />
        <path d="m49 150 56 28 114-57 89 45 74-37 M222 120l75-38" stroke="#78e6c6" strokeWidth="2" />
        <g fill="#a5ffe0">
          <circle cx="106" cy="178" r="3" /><circle cx="308" cy="166" r="3" /><circle cx="153" cy="154" r="3" />
        </g>
        <use href="#switch" transform="translate(18 127) scale(.74)" />
        <use href="#switch" transform="translate(272 68) scale(.64)" />
        <use href="#switch" transform="translate(338 112) scale(.82)" />
        <use href="#switch" transform="translate(167 94) scale(1.13)" />
        <use href="#switch" transform="translate(167 74) scale(1.13)" />
        <use href="#switch" transform="translate(167 54) scale(1.13)" />
        <path d="m202 54 18-9 18 9-18 9Z" fill="#8ef0cd" />
        <path d="m211 54 9-4.5 9 4.5-9 4.5Z" fill="#345568" />
      </g>
    </svg>
  )
}
