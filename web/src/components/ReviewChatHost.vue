<template>
  <div class="review-chat-host">
    <slot />
  </div>
</template>

<style scoped>
.review-chat-host {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 0;
  flex: 1;
  height: 100%;
  width: 100%;
}
.review-chat-host > :deep(.assistant-chat),
.review-chat-host > :deep(.chat) {
  flex: 1;
  min-width: 0;
  min-height: 0;
}
</style>
