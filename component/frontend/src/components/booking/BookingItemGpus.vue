<script setup lang="ts">
import { computed } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { Icon } from '@/components/icon'
import { Skeleton } from '@/components/ui/skeleton'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { getAllowedHardwareOptions } from '@/gen/oas/apiv4/@tanstack/vue-query.gen'

interface Props {
  /** Ids of the GPU profiles that a booking of the item reserves. */
  profiles: string[]
}

const { profiles } = defineProps<Props>()

const hardware = useQuery(
  computed(() => ({ ...getAllowedHardwareOptions(), enabled: profiles.length > 0 }))
)

// Only the profiles allowed to the user come with a name: the rest show their id.
const gpus = computed(() => {
  const allowed = new Map(
    hardware.data.value?.reservables?.vgpus?.map((vgpu) => [vgpu.id, vgpu.name])
  )
  return profiles.map((id) => ({ id, name: allowed.get(id) ?? id }))
})
const allNames = computed(() => gpus.value.map((gpu) => gpu.name).join(', '))
// One GPU per line, each next to its profile.
const tooltip = computed(() =>
  gpus.value.map(({ id, name }) => (name === id ? id : `${name} · ${id}`)).join('\n')
)
</script>

<template>
  <Skeleton v-if="profiles.length && hardware.isPending.value" class="h-3 w-32" />
  <TooltipProvider v-else-if="profiles.length">
    <Tooltip>
      <TooltipTrigger
        as="span"
        tabindex="0"
        data-slot="booking-item-gpus"
        class="flex min-w-0 cursor-default items-center gap-1 rounded-sm focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-700"
      >
        <Icon
          name="gpu"
          size="xs"
          stroke-color="gray-warm-600"
          class="shrink-0"
          aria-hidden="true"
        />
        <span aria-hidden="true" class="max-w-64 truncate">{{ gpus[0]?.name }}</span>
        <span
          v-if="gpus.length > 1"
          aria-hidden="true"
          data-slot="booking-item-gpus-more"
          class="shrink-0 rounded bg-gray-warm-200 px-1.5 font-semibold text-gray-warm-900"
        >
          +{{ gpus.length - 1 }}
        </span>
        <span class="sr-only">{{ allNames }}</span>
      </TooltipTrigger>
      <TooltipContent :title="tooltip" class="max-w-md whitespace-pre-line" />
    </Tooltip>
  </TooltipProvider>
</template>
