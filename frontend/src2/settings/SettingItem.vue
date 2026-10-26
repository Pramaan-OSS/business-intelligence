<script setup lang="ts">
const props = defineProps<{
	label: string
	description: string
    wideControls?: boolean
}>()
</script>

<template>
	<div class="flex items-start justify-between gap-8">
		<div class="flex flex-col" :class="wideControls ? 'w-1/2 min-w-0' : 'w-3/4'">
			<span class="text-p-base-medium">{{ label }}</span>
			<span class="text-p-sm text-ink-gray-5">
				{{ description }}
			</span>
		</div>
		<div class="flex h-full items-center justify-end" :class="wideControls ? 'w-1/2 min-w-0' : 'w-1/4'">
			<slot />
		</div>
	</div>
</template>
