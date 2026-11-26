import type { Meta, StoryObj } from '@storybook/vue3-vite'
import { TooltipProvider } from '@/components/ui/tooltip'
import ViewerSelect from './ViewerSelect.vue'
import type { Viewer } from '.'

const step = (status: string, progress: number): Viewer => ({
  id: 'browser-rdp',
  loading: true,
  status,
  tone: 'wait',
  progress
})

const others: Viewer[] = [
  {
    id: 'browser-vnc',
    loading: false,
    status: 'La última conexión RDP ha fallado',
    tone: 'error'
  },
  { ...step('Esperando el servicio RDP', 50), id: 'file-rdpgw' },
  { id: 'file-rdpvpn', loading: true, status: 'RDP rechazado', tone: 'error' },
  { id: 'file-spice', loading: false, status: 'Credenciales sin verificar', tone: 'warn' }
]

const states: Record<string, Viewer> = {
  'Esperando IP (10 %)': step('Esperando que el escritorio tenga IP', 10),
  'Pendiente (25 %)': step('Pendiente', 25),
  'Esperando RDP (50 %)': step('Esperando el servicio RDP', 50),
  'Verificando (80 %)': step('Verificando las credenciales', 80),
  'Tabla, verificando (pulsable)': { ...step('Verificando las credenciales', 80), loading: false },
  Listo: { id: 'browser-rdp', loading: false },
  Apagándose: {
    id: 'browser-rdp',
    loading: true,
    status: 'El escritorio se está apagando',
    tone: 'info'
  },
  'Sin verificar': {
    id: 'browser-rdp',
    loading: false,
    status: 'Credenciales sin verificar',
    tone: 'warn'
  },
  'Error (bloqueado)': { id: 'browser-rdp', loading: true, status: 'RDP rechazado', tone: 'error' },
  'Error (pulsable)': {
    id: 'browser-rdp',
    loading: false,
    status: 'La última conexión RDP ha fallado',
    tone: 'error'
  }
}

const meta = {
  title: 'Components/ViewerSelect',
  component: ViewerSelect
} satisfies Meta<typeof ViewerSelect>

export default meta
type Story = StoryObj<typeof meta>

export const AllStates: Story = {
  args: { viewers: [] },
  render: () => ({
    components: { TooltipProvider, ViewerSelect },
    setup: () => ({ states, others }),
    template: `
      <TooltipProvider><div class="grid grid-cols-[14rem_16rem_16rem] items-center gap-3">
        <template v-for="(viewer, name) in states" :key="name">
          <span class="text-sm">{{ name }}</span>
          <ViewerSelect :viewers="[viewer, ...others]" :selected-viewer="viewer.id" />
          <ViewerSelect :viewers="[viewer, ...others]" :selected-viewer="viewer.id" button-size="sm" dense />
        </template>
      </div></TooltipProvider>`
  })
}
