/** Makes up messy machine files. A new set every time the page opens, and never two alike in one set. */

import type { Row } from './api'

export interface MessyFile {
  id: string
  name: string
  machine: string
  note: string
  text: string
  /** What each odd thing really means. Only the tests look at this. */
  truth: { columns: Record<string, string>; words: Record<string, Record<string, string>> }
}

type Random = () => number
const pick = <T>(random: Random, from: readonly T[]): T => from[Math.floor(random() * from.length)]!
const shuffle = <T>(random: Random, from: readonly T[]): T[] => {
  const list = [...from]
  for (let i = list.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1))
    ;[list[i], list[j]] = [list[j]!, list[i]!]
  }
  return list
}
const between = (random: Random, low: number, high: number) => low + Math.floor(random() * (high - low + 1))

const MACHINES = [
  'NanoRead 200', 'BioScan X4', 'QuantaPlate 96', 'HelixPrep Duo', 'CryoTrack 8', 'SpectraOne', 'PipetPro 12', 'GenoSort M',
  'CellCount Mini', 'AquaSpin 3', 'LumaPlate 5', 'OrbitMix S',
]
const PEOPLE = ['Kim', 'Lee', 'Ana', 'Omar', 'Jo', 'Priya']
const NAMES = ['Frog skin', 'Goat muscle', 'Sheep lung', 'Horse serum', 'Cow plasma', 'Dog liver', 'Cat kidney', 'Quail egg', 'Trout gill', 'Bee gut', 'Duck heart', 'Eel fin']

const HEADERS: Record<string, readonly string[]> = {
  'Sample ID': ['Specimen No.', 'Tube #', 'SID', 'Barcode', 'Vial Code', 'Accession'],
  Name: ['Label', 'Descr.', 'Sample Desc', 'Specimen Label', 'What'],
  Type: ['Matrix', 'Material', 'Specimen Kind', 'Mtx', 'Sample Matrix'],
  Status: ['Verdict', 'QC', 'Result Flag', 'Outcome', 'QC Call', 'Disposition'],
  Freezer: ['Stored In', 'Storage Loc', 'Rack', 'Cold Store'],
  Collected: ['Drawn On', 'Date Taken', 'Coll. Dt', 'Sampled'],
}
const VOLUME = [['Vol (uL)', 1000], ['volume_ul', 1000], ['Vol. [µL]', 1000], ['Remaining (mL)', 1], ['Fill mL', 1]] as const
const CONCENTRATION = [
  ['Conc (ng/mL)', 1e6], ['Reading [ug/mL]', 1e3], ['conc_mg_per_ml', 1], ['Measured (mg/mL)', 1], ['Titer (ng/uL)', 1e3],
] as const
const EXTRA = ['Operator', 'Analyst', 'Run By', 'User', 'Tech']

const STATUS_WORDS = [
  { Accepted: 'PASS', Rejected: 'FAIL', Flagged: 'REVIEW' },
  { Accepted: 'fine', Rejected: 'bad', Flagged: 'check again' },
  { Accepted: 'ok', Rejected: 'discard', Flagged: 'borderline' },
  { Accepted: 'Good', Rejected: 'Unusable', Flagged: 'Suspicious' },
  { Accepted: 'approved', Rejected: 'not ok', Flagged: 'look at this' },
  { Accepted: 'passed QC', Rejected: 'failed QC', Flagged: 'needs review' },
] as const
const TYPE_WORDS = [
  { Blood: 'whole blood', Plasma: 'EDTA plasma', Serum: 'serum (spun)', DNA: 'gDNA', RNA: 'total RNA' },
  { Blood: 'BLD', Plasma: 'PLASM', Serum: 'SRM', DNA: 'genomic DNA', RNA: 'mRNA' },
  { Blood: 'Bld.', Plasma: 'Plas.', Serum: 'Ser.', DNA: 'dna extract', RNA: 'rna extract' },
] as const
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const DATES: readonly ((iso: string) => string)[] = [
  (iso) => iso.replaceAll('-', ''),
  (iso) => `${iso.slice(8)}-${MONTHS[Number(iso.slice(5, 7)) - 1]}-${iso.slice(0, 4)}`,
  (iso) => `${MONTHS[Number(iso.slice(5, 7)) - 1]} ${Number(iso.slice(8))} ${iso.slice(0, 4)}`,
  (iso) => `${iso} 08:15:00`,
  (iso) => iso.replaceAll('-', '/'),
]

interface Machine {
  name: string
  delimiter: string
  intro: boolean
  columns: { ours: string; header: string }[]
  volumeScale: number
  concentrationScale: number
  status: Record<string, string>
  type: Record<string, string>
  date: (iso: string) => string
  sciNotation: boolean
}

function makeMachine(random: Random, name: string, delimiter: string, statusAt: number, typeAt: number, dateAt: number, sci: boolean): Machine {
  const [volume, volumeScale] = pick(random, VOLUME)
  const [concentration, concentrationScale] = pick(random, CONCENTRATION)
  const optional = shuffle(random, ['Freezer', 'Collected', 'Amount mL']).slice(0, 2)
  const columns = ['Name', 'Type', 'Status', 'Concentration mg/mL', ...optional].map((ours) => ({
    ours,
    header: ours === 'Amount mL' ? volume : ours === 'Concentration mg/mL' ? concentration : pick(random, HEADERS[ours]!),
  }))
  columns.push({ ours: '', header: pick(random, EXTRA) })
  return {
    name, delimiter, volumeScale, concentrationScale, sciNotation: sci,
    intro: true,
    columns: [{ ours: 'Sample ID', header: pick(random, HEADERS['Sample ID']!) }, ...shuffle(random, columns)],
    status: STATUS_WORDS[statusAt]!, type: TYPE_WORDS[typeAt]!, date: DATES[dateAt]!,
  }
}

const plain = (value: number) => String(Number(value.toPrecision(6)))
const clock = (random: Random) => `${String(between(random, 7, 18)).padStart(2, '0')}:${String(between(random, 0, 59)).padStart(2, '0')}`

type Trouble = 'twice' | 'short' | 'notNumber' | 'blank'
const TROUBLE: readonly Trouble[] = ['twice', 'short', 'notNumber', 'blank']

function makeFile(random: Random, machine: Machine, rows: Row[], fresh: { id: string; name: string; type: string }[], troubles: Trouble[], today: Date, nth: number): MessyFile {
  const truth: MessyFile['truth'] = { columns: {}, words: { Status: {}, Type: {} } }
  for (const { ours, header } of machine.columns) truth.columns[header] = ours
  const day = new Date(today.getTime() - between(random, 1, 9) * 864e5).toISOString().slice(0, 10)
  const samples = [
    ...rows.map((row) => ({ id: row.rowId, name: row.fields.Name ?? '', type: row.fields.Type ?? 'Blood', freezer: row.fields.Freezer ?? '', collected: row.fields.Collected || day })),
    ...fresh.map(({ id, name, type }) => ({ id, name, type, freezer: `${pick(random, ['A', 'B', 'C'])}${between(random, 1, 4)}`, collected: day })),
  ]
  // Every verdict shows up in every file, so what you teach it once covers the machine's next file.
  const verdicts = shuffle(random, samples.map((_, i) => (['Accepted', 'Rejected', 'Flagged'] as const)[i % 3]!))
  const lines = shuffle(random, samples.map((sample, i) => {
    const concentration = (between(random, 11, 98) / 10) * 10 ** -between(random, 1, 3)
    const cells: Record<string, string> = {
      'Sample ID': sample.id,
      Name: sample.name,
      Type: machine.type[sample.type] ?? sample.type,
      Status: machine.status[verdicts[i]!]!,
      Freezer: sample.freezer,
      Collected: machine.date(sample.collected),
      'Amount mL': plain((between(random, 2, 30) / 4) * machine.volumeScale),
      'Concentration mg/mL': machine.sciNotation
        ? (concentration * machine.concentrationScale).toExponential(1)
        : plain(concentration * machine.concentrationScale),
      '': pick(random, PEOPLE),
    }
    return cells
  }))
  const at = shuffle(random, lines.map((_, i) => i))
  const write = (cells: Record<string, string>) => machine.columns.map(({ ours }) => cells[ours]!)
  if (troubles.includes('blank')) lines[at[0]!]!['Concentration mg/mL'] = 'n/a'
  if (troubles.includes('notNumber')) lines[at[1]!]!['Concentration mg/mL'] = pick(random, ['<LOD', 'ERR', 'overflow', '#VALUE!'])
  const table = lines.map(write)
  if (troubles.includes('short')) table[at[2]!] = table[at[2]!]!.slice(0, 3)
  if (troubles.includes('twice')) {
    const again: Record<string, string> = { ...lines[at.at(-1)!]!, Status: machine.status[lines[at.at(-1)!]!.Status === machine.status.Accepted ? 'Rejected' : 'Accepted']! }
    table.push(write(again))
  }
  for (const cells of lines) {
    for (const [ours, words] of [['Status', machine.status], ['Type', machine.type]] as const) {
      for (const [right, word] of Object.entries(words)) if (cells[ours] === word) truth.words[ours]![word] = right
    }
  }
  const quote = (cell: string) => (cell.includes(machine.delimiter) || cell.includes('"') ? `"${cell.replaceAll('"', '""')}"` : cell)
  const run = between(random, 1000, 9999)
  const intro = [`Instrument: ${machine.name}`, `Run ${run} at ${clock(random)}`, '']
  const body = [machine.columns.map((c) => c.header), ...table].map((cells) => cells.map(quote).join(machine.delimiter))
  return {
    id: `${machine.name}-${run}-${nth}`,
    name: `${machine.name.toLowerCase().replaceAll(' ', '_')}_run${run}.csv`,
    machine: machine.name,
    note: nth === 0 ? 'New machine' : 'Same machine, next run',
    text: [...intro, ...body].join('\r\n') + '\r\n',
    truth,
  }
}

/** Three files from two machines: the first machine sends two, so you can see that it learned. */
export function makeMessyFiles(rows: Row[], options: { random?: Random; avoid?: string[]; today?: Date } = {}): MessyFile[] {
  const { random = Math.random, avoid = [], today = new Date() } = options
  const names = shuffle(random, MACHINES.filter((name) => !avoid.includes(name)))
  const delimiters = shuffle(random, [',', ';', '\t', '|'])
  const statuses = shuffle(random, STATUS_WORDS.map((_, i) => i))
  const types = shuffle(random, TYPE_WORDS.map((_, i) => i))
  const dates = shuffle(random, DATES.map((_, i) => i))
  const sciFirst = random() < 0.5
  const make = (i: number, sci: boolean) => makeMachine(random, names[i]!, delimiters[i]!, statuses[i]!, types[i]!, dates[i]!, sci)
  const one = make(0, sciFirst)
  const two = make(1, !sciFirst)
  const mixed = shuffle(random, rows)
  const size = Math.min(4, Math.floor(mixed.length / 3))
  const highest = Math.max(0, ...rows.map((row) => Number(row.rowId.match(/(\d+)$/)?.[1] ?? 0)))
  const newNames = shuffle(random, NAMES)
  // Never a broken line in the first file: its words would be lost, and the machine's next file would have to ask.
  const plans = [
    shuffle(random, TROUBLE.filter((t) => t !== 'short')),
    ...shuffle(random, [['short', 'notNumber'], ['twice', 'blank'], ['short', 'twice']] as Trouble[][]),
  ]
  let next = 0
  // The two runs of one machine use different samples, so neither undoes the other.
  return [one, one, two].map((machine, i) => {
    // The first file has every kind of material, so its answers cover the next one.
    const kinds = i === 0 ? ['Blood', 'Plasma', 'Serum', 'DNA', 'RNA'] : [0, 1, 2].map(() => pick(random, ['Blood', 'Plasma', 'Serum', 'DNA', 'RNA']))
    const fresh = kinds.map((type) => ({ type, id: `S-${highest + 1 + next}`, name: newNames[next++]! }))
    return makeFile(random, machine, mixed.slice(i * size, (i + 1) * size), fresh, plans[i]!.slice(0, 2), today, i === 1 ? 1 : 0)
  })
}
