/// <reference types="vite/client" />
/// <reference types="vite-svg-loader" />

declare module '@isard/guacamole-common-js' {
  import * as Guacamole from 'guacamole-common-js'
  const GuacamoleCommon: typeof Guacamole & {
    AudioContextFactory: { singleton: AudioContext | null }
  }
  export default GuacamoleCommon
}

declare const __APP_VERSION__: string

declare module 'punycode/punycode.es6.js' {
  export function toUnicode(input: string): string
}
