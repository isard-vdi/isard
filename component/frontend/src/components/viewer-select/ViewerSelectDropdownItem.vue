<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { cn } from '@/lib/utils'

import {
  type Viewer,
  ViewerProgressFill,
  ViewerStatusFlag,
  viewerFlagBackground,
  viewerIsErrorLocked,
  viewerIsFlagged,
  viewerIsLocked
} from '.'

import { Button } from '@/components/ui/button'
import { DropdownMenuItem } from '@/components/ui/dropdown-menu'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'

const { t } = useI18n()

interface Props {
  viewer: Viewer
  tooltipDismissed?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  tooltipDismissed: false
})

const emit = defineEmits<{
  select: []
  dismissTooltip: []
}>()

const tooltipOpen = ref(false)

const handleDismiss = () => {
  tooltipOpen.value = false
  emit('dismissTooltip')
}
</script>

<template>
  <DropdownMenuItem
    :class="{ 'cursor-default data-[highlighted]:[&_button]:no-underline': props.viewer.loading }"
    @click="(!props.viewer.loading || props.viewer.status) && emit('select')"
  >
    <Tooltip
      :disabled="props.tooltipDismissed && !props.viewer.status"
      :open="tooltipOpen"
      @update:open="tooltipOpen = $event"
    >
      <TooltipTrigger as-child>
        <Button
          :class="
            cn(
              'relative isolate mr-2 w-full justify-start overflow-hidden motion-safe:transition-colors motion-safe:duration-300',
              // Frames the bar: on the white menu it would float under the label.
              props.viewer.progress !== undefined && 'bg-gray-warm-100 hover:no-underline',
              viewerIsLocked(props.viewer) && 'text-gray-warm-400',
              viewerIsFlagged(props.viewer) && [
                viewerFlagBackground(props.viewer, 'menu'),
                'pl-[44px]'
              ],
              viewerIsErrorLocked(props.viewer) && 'text-gray-warm-500 hover:no-underline'
            )
          "
          hierarchy="link-gray"
          :icon="props.viewer.loading && !viewerIsFlagged(props.viewer) ? 'loading-02' : ''"
          icon-size="md"
          icon-class="motion-safe:animate-[spin_2s_linear_infinite]"
          :disabled="props.viewer.loading && !props.viewer.status"
          :aria-disabled="props.viewer.loading ? 'true' : undefined"
          :aria-label="
            props.viewer.status
              ? `${t(`viewers.${props.viewer.id}`)}: ${props.viewer.status}`
              : undefined
          "
        >
          <ViewerProgressFill :viewer="props.viewer" surface="menu" dense />
          <ViewerStatusFlag v-if="viewerIsFlagged(props.viewer)" :viewer="props.viewer" />
          <span>{{ t(`viewers.${props.viewer.id}`) }}</span>
        </Button>
      </TooltipTrigger>
      <TooltipContent v-if="props.viewer.status" :title="props.viewer.status" side="left" />
      <TooltipContent
        v-else
        :title="t(`viewers.tooltip.${props.viewer.id}.title`)"
        :subtitle="t(`viewers.tooltip.${props.viewer.id}.description`)"
        :dismiss-label="t('viewers.tooltip-dismiss')"
        side="left"
        @dismiss="handleDismiss"
      />
    </Tooltip>
  </DropdownMenuItem>
</template>
