// Loose types for the scripts that came from JavaScript; this file compiles to nothing.
// shortcut: elements, event targets and Object.entries/values take any property, so a misspelt DOM property or a wrong
// field of /api data is not caught; type the lookups ($, querySelector<T>) and the API answers to tighten it.
interface Element { [name: string]: any; setAttribute(name: string, value: string | number | boolean): void }
interface EventTarget { [name: string]: any }
interface Window {
  agentsNow?: any;       // agents-now.ts: the live worker view, if it loaded
  agentsHistory?: any;   // agents-history.ts: the history cards, if they loaded
}
interface ObjectConstructor { entries(o: any): [string, any][]; values(o: any): any[] }
