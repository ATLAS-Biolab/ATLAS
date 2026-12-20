<template>
  <section
    class="chat"
    :class="{
      'chat--message-nav-rail': showMessageRail,
      'chat--hide-head': hideHead,
      'chat--selecting': !!selection,
      'chat--hero-empty': isHeroEmpty,
    }"
  >
    <div class="chat-hero-aura" :class="{ 'is-active': isHeroEmpty }" aria-hidden="true">
      <span class="chat-hero-aura-core" />
      <span class="chat-hero-aura-accent" />
    </div>
    <header v-if="!hideHead" class="chat-pane-head">
      <span class="chat-pane-head-label">
        <AtlasIcon name="i-bot" size="sm" /> {{ t("chat.title") }}
      </span>
      <div class="chat-pane-head-actions">
        <ChatMessageNav
          v-if="messageNavVariant === 'dropdown'"
          :items="userNavItems"
          :active-id="activeUserMessageId"
          variant="dropdown"
          @navigate="scrollToMessage"
        />
      </div>
    </header>

    <div class="chat-scroll-wrapper">
      <main
        ref="listRef"
        class="chat-scroll"
        :data-shade="shade"
        @scroll.passive="onScroll"
        @wheel.passive="onWheel"
        @touchstart.passive="onTouchStart"
        @touchmove.passive="onTouchMove"
      >
      <div class="chat-flow">
      <div v-if="historyLoading" class="chat-empty chat-empty--loading" aria-busy="true">
        <span class="chat-loading-spinner" aria-hidden="true" />
        <h3>{{ t("chat.empty.loadingTitle") }}</h3>
        <p>{{ t("chat.empty.loadingBody") }}</p>
      </div>
      <div v-else-if="!messages.length && welcomeMessage" class="turn agent">
        <div class="msg-block msg-block--agent">
          <div class="atext">{{ welcomeMessage }}</div>
        </div>
      </div>
      <div v-else-if="!messages.length" class="chat-empty chat-empty--start">
        <template v-if="emptyTitle || emptySubtitle">
          <h3 class="chat-greeting">{{ emptyTitle }}</h3>
          <p v-if="emptySubtitle" class="chat-greeting-sub">{{ emptySubtitle }}</p>
        </template>
        <template v-else>
          <h3 class="chat-greeting">
            <span>{{ t("chat.empty.startTitle") }}</span><template v-if="auth.displayName">{{ " " }}<span class="chat-greeting-name">{{ auth.displayName }}</span></template>
          </h3>
        </template>
      </div>
      <div v-else-if="historyHasMore" class="chat-load-older">
        <button
          type="button"
          class="chat-load-older-btn"
          :disabled="historyLoadingOlder"
          @click="requestOlder"
        >
          {{ historyLoadingOlder ? t("common.loading") : t("chat.history.loadOlder") }}
        </button>
      </div>

      <template v-for="turn in chatTurns" :key="turn.id">
        <!-- user bubble -->
        <div
          v-if="turn.role === 'user'"
          class="turn user"
          :class="[
            turnSelectClass(turn),
            { 'turn--editing': editingUserId === turn.msg.id },
          ]"
          :data-message-id="turn.msg.id"
          :data-turn-id="turn.id"
          data-is-user="true"
          @click="toggleTurn(turn)"
        >
          <input
            v-if="showTurnCheck(turn)"
            type="checkbox"
            class="turn-check atlas-check"
            :checked="turnChecked(turn)"
            :disabled="!turnSelectable(turn)"
            :aria-label="t('chat.selectTurn')"
            @click.stop="toggleTurn(turn)"
          />
          <div v-if="editingUserId === turn.msg.id" class="turn-editor">
            <ChatAttachmentStrip
              v-if="messageAttachments(turn.msg).length"
              :attachments="messageAttachments(turn.msg)"
              :project-id="projectId"
              :session-id="sessionId"
              @open-file="emit('open-file', $event)"
            />
            <div v-if="turn.projection.mentions.length" class="turn-editor-mentions">
              <span v-for="mention in turn.projection.mentions" :key="mention.id">@{{ mention.label }}</span>
            </div>
            <textarea
              :ref="bindEditInput"
              v-model="editDraft"
              class="turn-editor-input"
              rows="2"
              :disabled="editBusy"
              @input="resizeEditField"
              @keydown="onEditKeydown"
            />
            <p
              v-if="editConflictKind === 'reconfirm'"
              class="turn-editor-notice turn-editor-notice--conflict"
              data-testid="turn-editor-conflict"
              role="alert"
            >{{ t("chat.replaceTurn.sourceChanged") }}</p>
            <p
              v-else-if="editConflictKind === 'stale'"
              class="turn-editor-notice turn-editor-notice--conflict"
              data-testid="turn-editor-stale"
              role="alert"
            >{{ t("chat.replaceTurn.noLongerEditable") }}</p>
            <p
              v-else-if="editConflictKind === 'preview_failed'"
              class="turn-editor-notice turn-editor-notice--conflict"
              data-testid="turn-editor-preview-failed"
              role="alert"
            >{{ t("chat.replaceTurn.previewFailed") }}</p>
            <p
              v-else-if="editPreview?.has_active_tasks"
              class="turn-editor-notice"
              data-testid="turn-editor-active-hint"
              role="status"
            >{{ t("chat.replaceTurn.activeTasksHint") }}</p>
            <div class="turn-editor-bar">
              <button
                type="button"
                class="atlas-btn"
                :class="{ 'is-loading': editSubmitting }"
                :disabled="editSubmitting"
                :aria-busy="editSubmitting"
                @click="cancelEdit"
              >
                <span v-if="editSubmitting" class="turn-editor-spinner" aria-hidden="true" />
                {{ t("common.cancel") }}
              </button>
              <button
                type="button"
                class="atlas-btn atlas-btn-primary"
                :class="{ 'is-loading': editBusy }"
                :disabled="editBusy || editConflictKind === 'stale' || !canSubmitEdit"
                :aria-busy="editBusy"
                @click="submitEdit"
              >
                <span v-if="editBusy" class="turn-editor-spinner" aria-hidden="true" />
                {{
                  editConflictKind === "reconfirm"
                    ? t("chat.replaceTurn.confirmAgain")
                    : editConflictKind === "preview_failed"
                      ? t("chat.replaceTurn.retryPreview")
                      : t("chat.composer.send")
                }}
              </button>
            </div>
          </div>
          <div v-else class="msg-block msg-block--user">
            <span
              v-if="turn.msg.data?.origin === 'assistant'"
              class="user-origin"
              data-testid="assistant-origin"
            >{{ t("chat.assistant.dispatchedBy") }}</span>
            <ChatAttachmentStrip
              v-if="messageAttachments(turn.msg).length"
              :attachments="messageAttachments(turn.msg)"
              :project-id="projectId"
              :session-id="sessionId"
              :resolve-url="attachmentUrl"
              @open-file="emit('open-file', $event)"
            />
            <!-- Plan approval and form Cancel are replies, not pick lists.
                 (Pure plan-button clicks never reach here; chatTurns drops them.) -->
            <CollapsibleUserBubble
              v-if="editingUserId !== turn.msg.id && feedbackReplyAsUserText(turn.feedbackReply)"
              :expanded="expandedUserBubbles.has(turn.msg.id)"
              :selection-active="Boolean(selection && turnSelectable(turn))"
              @update:expanded="setUserBubbleExpanded(turn.msg.id, $event)"
              @collapsible-change="setUserBubbleCollapsible(turn.msg.id, $event)"
            >{{ feedbackReplyAsUserText(turn.feedbackReply) }}</CollapsibleUserBubble>
            <div
              v-else-if="editingUserId !== turn.msg.id && turn.feedbackReply?.items.length"
              class="feedback-reply-card"
              :class="{
                'feedback-reply-card--chips': turn.feedbackReply.items.every((item) => !item.label),
              }"
            >
              <template v-if="turn.feedbackReply.items.every((item) => !item.label)">
                <span
                  v-for="(item, idx) in turn.feedbackReply.items"
                  :key="idx"
                  class="feedback-reply-chip"
                >{{ item.value }}</span>
              </template>
              <template v-else>
                <div
                  v-for="(item, idx) in turn.feedbackReply.items"
                  :key="idx"
                  class="feedback-reply-item"
                >
                  <div v-if="item.label" class="feedback-reply-q">{{ item.label }}</div>
                  <div class="feedback-reply-a">{{ item.value }}</div>
                </div>
              </template>
            </div>
            <CollapsibleUserBubble
              v-else-if="editingUserId !== turn.msg.id && (turn.projection.parts?.length || turn.projection.text || turn.projection.quotes.length || turn.projection.mentions.length)"
              :expanded="expandedUserBubbles.has(turn.msg.id)"
              :selection-active="Boolean(selection && turnSelectable(turn))"
              @update:expanded="setUserBubbleExpanded(turn.msg.id, $event)"
              @collapsible-change="setUserBubbleCollapsible(turn.msg.id, $event)"
            >
              <template v-for="(part, pi) in turn.projection.parts" :key="`p:${pi}`">
                <ComposerInlineChip
                  v-if="part.type === 'quote'"
                  :tone="resolvedTheme === 'dark' ? 'on-dark' : 'default'"
                  :label="fileQuoteChipText(part.quote.path, part.quote.excerpt)"
                  :preview="part.quote.excerpt"
                  :preview-title="isMessageQuote(part.quote) ? t('chat.composer.quote') : fileBasename(part.quote.path)"
                  :remove-label="t('chat.composer.quoteRemove')"
                  @activate="onQuoteChipActivate(part.quote)"
                >
                  <template #icon>
                    <AtlasIcon v-if="isMessageQuote(part.quote)" name="i-quote" size="sm" />
                    <FileTypeGlyph v-else :filename="fileBasename(part.quote.path)" compact />
                  </template>
                </ComposerInlineChip>
                <ComposerInlineChip
                  v-else-if="part.type === 'mention'"
                  :tone="resolvedTheme === 'dark' ? 'on-dark' : 'default'"
                  :label="`@${part.mention.label}`"
                  :remove-label="t('chat.mention.remove', { label: part.mention.label })"
                  @activate="onUserMentionOpen(part.mention)"
                >
                  <template #icon>
                    <PluginPackIcon
                      v-if="mentionIconUrl(part.mention)"
                      :src="mentionIconUrl(part.mention)"
                      :fallback="userMentionIcon(part.mention)"
                      size="sm"
                    />
                    <FileTypeGlyph
                      v-else-if="part.mention.kind === 'workspace_path'"
                      :filename="part.mention.label"
                      compact
                    />
                    <AtlasIcon v-else :name="userMentionIcon(part.mention)" size="sm" />
                  </template>
                </ComposerInlineChip>
                <span v-else-if="part.text" class="ububble-text">{{ part.text }}</span>
              </template>
            </CollapsibleUserBubble>
            <div
              v-if="
                editingUserId !== turn.msg.id &&
                (turn.copyText || isLatestUser(turn.msg.id) || collapsibleUserBubbles.has(turn.msg.id))
              "
              class="msg-actions msg-actions--end"
              :class="{ 'is-revealed': isLatestUser(turn.msg.id) || isCopied(turn.msg.id) }"
            >
              <AtlasPopover
                v-if="collapsibleUserBubbles.has(turn.msg.id)"
                variant="tooltip"
                :gap="6"
              >
                <template #trigger>
                  <button
                    type="button"
                    class="msg-copy msg-toggle"
                    :class="{ 'is-expanded': expandedUserBubbles.has(turn.msg.id) }"
                    :aria-label="
                      expandedUserBubbles.has(turn.msg.id)
                        ? t('chat.collapseMessage')
                        : t('chat.expandMessage')
                    "
                    :aria-expanded="expandedUserBubbles.has(turn.msg.id)"
                    @click.stop="toggleUserBubbleExpanded(turn.msg.id)"
                  >
                    <AtlasIcon name="i-chevron" size="sm" class="msg-toggle-chev" />
                  </button>
                </template>
                {{
                  expandedUserBubbles.has(turn.msg.id)
                    ? t("chat.collapseMessage")
                    : t("chat.expandMessage")
                }}
              </AtlasPopover>
              <AtlasPopover v-if="turn.copyText" variant="tooltip" :gap="6">
                <template #trigger>
                  <button
                    type="button"
                    class="msg-copy"
                    :class="{ 'is-copied': isCopied(turn.msg.id) }"
                    :aria-label="isCopied(turn.msg.id) ? t('common.copied') : t('chat.copyMessage')"
                    @click="copyMessage(turn.msg.id, turn.copyText)"
                  >
                    <AtlasIcon :name="isCopied(turn.msg.id) ? 'i-check' : 'i-copy'" size="sm" />
                  </button>
                </template>
                {{ isCopied(turn.msg.id) ? t("common.copied") : t("common.copy") }}
              </AtlasPopover>
              <AtlasPopover v-if="isLatestUser(turn.msg.id) && !reviewQuerying" variant="tooltip" :gap="6">
                <template #trigger>
                  <button
                    type="button"
                    class="msg-copy"
                    :aria-label="t('chat.editMessage')"
                    @click="startEdit(turn)"
                  >
                    <AtlasIcon name="i-pencil" size="sm" />
                  </button>
                </template>
                {{ t("chat.editMessage") }}
              </AtlasPopover>
            </div>
          </div>
        </div>

        <!-- live agent turn: timeline order (messages + sub-agents interleaved) -->
        <div v-else-if="turn.isLive" class="turn agent" :data-turn-id="turn.id">
          <template v-for="step in liveTimeline(turn)" :key="step.key">
            <ImageGenerationCard
              v-if="step.kind === 'trace' && isImageGenTrace(step.msg) && isTraceRunning(step.msg)"
              :message="step.msg"
            />
            <div
              v-else-if="step.kind === 'trace'"
              class="trace"
              :class="{ err: isErrorTrace(step.msg) }"
            >
              <button
                type="button"
                class="trace-sum"
                :class="{ 'is-static': !traceHasBody(step.msg) }"
                @click="traceHasBody(step.msg) && toggleTrace(step.msg)"
              >
                <AtlasIcon class="trace-ic" :name="traceIcon(step.msg)" size="sm" />
                <span class="trace-title">{{ traceTitle(step.msg) }}</span>
                <span v-if="isDegradedTrace(step.msg)" class="trace-degraded" :title="t('chat.trace.degradedHint')">
                  {{ t("chat.trace.degraded") }}
                </span>
                <span v-if="traceSummary(step.msg)" class="trace-remark">{{
                  traceSummary(step.msg)
                }}</span>
                <span v-if="isTraceRunning(step.msg)" class="trace-run">
                  <i class="dot" />{{ t("chat.trace.running") }}
                </span>
                <AtlasIcon
                  v-if="traceHasBody(step.msg)"
                  class="trace-chev"
                  :class="{ open: isTraceOpen(step.msg) }"
                  name="i-chevron"
                  size="sm"
                />
              </button>
              <div
                v-if="isTraceOpen(step.msg) && traceBody(step.msg)"
                class="trace-body"
                :class="{
                  'trace-body--thinking': isThinkingTrace(step.msg),
                  'trace-body--follow': isTraceRunning(step.msg),
                }"
              >{{
                traceBody(step.msg)
              }}</div>
            </div>

            <div v-else-if="step.kind === 'error'" class="turn agent">
              <div class="atext err-text">{{ errorMessageText(step.msg) }}</div>
            </div>

            <p
              v-else-if="step.kind === 'notice'"
              class="assistant-action-notice"
              data-testid="assistant-action-notice"
              role="status"
            >{{ step.text }}</p>

            <div v-else-if="step.kind === 'agent'" class="turn agent">
              <div class="msg-block msg-block--agent">
                <MarkdownMessage
                  v-if="
                    showAgentBubbleText(step.msg) &&
                    useMarkdown(step.msg) &&
                    assistantVisibleText(step.msg.display_content)
                  "
                  class="atext"
                  :content="assistantVisibleText(step.msg.display_content)"
                  :interactive="linkWorkspacePaths"
                  :project-id="projectId"
                  :session-id="sessionId"
                  @open-file="forwardOpenFile"
                />
                <div
                  v-else-if="
                    showAgentBubbleText(step.msg) && assistantVisibleText(step.msg.display_content)
                  "
                  class="atext"
                >{{ assistantVisibleText(step.msg.display_content) }}</div>
                <MessageUiSurface
                  v-if="uiBlock(step.msg) && !isInteractiveUiMessage(step.msg)"
                  :block="uiBlock(step.msg)!"
                  :readonly="readonly"
                  :project-id="projectId"
                  :session-id="sessionId"
                  @feedback="(value) => $emit('feedback', value)"
                  @open-file="forwardOpenFile"
                  @open-artifact="(path) => $emit('open-artifact', path)"
                />
              </div>
            </div>

            <SubagentRunCard
              v-else-if="step.kind === 'subagent'"
              :variant="
                normalizeSubagentStatus(step.card.status) === 'running' ? 'live' : 'fold'
              "
              :title="subagentCardTitle(step.card)"
              :status="step.card.status"
              :status-label="subagentStateLabel(step.card.status)"
              :preview="subagentLivePreview(step.card)"
              @click="openSubagentDetail(step.card)"
            />
          </template>
          <ContinueRail
            v-if="turn.continueRail && turn.id === continueRailTurnId"
            :rail="turn.continueRail"
            @pick="onContinueRailPick"
          />
          <p
            v-if="liveStatusHint"
            class="thinking-hint"
            :class="{ 'thinking-hint--bubble': hideProcess }"
            aria-live="polite"
            :aria-label="liveStatusHint"
          >
            <span class="thinking-label">{{ liveStatusHint }}</span>
            <span class="thinking-dots" aria-hidden="true">
              <i
                v-for="i in 3"
                :key="i"
                class="thinking-dot"
                :style="{ animationDelay: `${(i - 1) * 0.16}s` }"
              />
            </span>
          </p>
        </div>

        <!-- completed agent turn: fold traces + finished sub-agents; interactive UI stays outside -->
        <div
          v-else
          class="turn agent"
          :class="turnSelectClass(turn)"
          :data-turn-id="turn.id"
          @click="toggleTurn(turn)"
        >
          <input
            v-if="showTurnCheck(turn)"
            type="checkbox"
            class="turn-check atlas-check"
            :checked="turnChecked(turn)"
            :disabled="!turnSelectable(turn)"
            :aria-label="t('chat.selectTurn')"
            @click.stop="toggleTurn(turn)"
          />
          <div
            v-if="!readonly && !hideProcess && (turn.processMsgs.length || turn.feedbackAnswer || foldedSubagentCards(turn).length)"
            class="process-fold"
          >
            <button type="button" class="process-sum" @click="toggleProcess(turn.id)">
              <span class="process-label">
                <span>{{ t("chat.process.label") }}</span>
                <template v-if="runDurationLabel(turn)">{{ " " }}<span class="process-duration">{{ runDurationLabel(turn) }}</span></template>
              </span>
              <AtlasIcon class="process-chev" :class="{ open: isProcessOpen(turn) }" name="i-chevron" size="sm" />
            </button>
            <div v-if="isProcessOpen(turn)" class="process-body">
              <div v-if="turn.feedbackAnswer" class="process-item">
                <div class="trace-ln">
                  <AtlasIcon class="trace-ln-ic" name="i-check" size="sm" />
                  <span class="k">{{ t("chat.trace.selected") }}</span>
                  <span v-if="!turn.feedbackItems.length" class="v">{{ turn.feedbackAnswer }}</span>
                </div>
                <div v-if="turn.feedbackItems.length" class="feedback-reply-summary">
                  <div
                    v-for="(item, idx) in turn.feedbackItems"
                    :key="idx"
                    class="feedback-reply-summary-item"
                  >
                    <span v-if="item.label" class="feedback-reply-summary-q">{{ item.label }}</span>
                    <span class="feedback-reply-summary-a">{{ item.value }}</span>
                  </div>
                </div>
              </div>
              <div v-for="step in processTimeline(turn)" :key="step.key" class="process-item">
                <template v-if="step.kind === 'msg'">
                  <div
                    v-if="renderKind(step.msg) === 'trace'"
                    class="process-trace"
                    :class="{ open: isProcessStepOpen(step.msg), err: isErrorTrace(step.msg) }"
                  >
                    <button
                      type="button"
                      class="trace-ln process-step-sum"
                      :class="{ 'is-static': !traceHasBody(step.msg) }"
                      @click="traceHasBody(step.msg) && toggleProcessStep(step.msg)"
                    >
                      <AtlasIcon class="trace-ln-ic" :name="traceIcon(step.msg)" size="sm" />
                      <span class="k">{{ traceTitle(step.msg) }}</span>
                      <span v-if="isDegradedTrace(step.msg)" class="trace-degraded" :title="t('chat.trace.degradedHint')">
                        {{ t("chat.trace.degraded") }}
                      </span>
                      <span v-if="traceSummary(step.msg)" class="v muted">{{
                        traceSummary(step.msg)
                      }}</span>
                      <AtlasIcon
                        v-if="traceHasBody(step.msg)"
                        class="process-step-chev"
                        :class="{ open: isProcessStepOpen(step.msg) }"
                        name="i-chevron"
                        size="sm"
                      />
                    </button>
                    <pre
                      v-if="isProcessStepOpen(step.msg) && traceBody(step.msg)"
                      class="trace-body"
                      :class="{ 'trace-body--thinking': isThinkingTrace(step.msg) }"
                    >{{ traceBody(step.msg) }}</pre>
                  </div>
                  <div v-else-if="renderKind(step.msg) === 'error'" class="trace-ln err">
                    {{ errorMessageText(step.msg) }}
                  </div>
                  <div
                    v-else-if="renderKind(step.msg) === 'agent' && assistantVisibleText(step.msg.display_content)"
                    class="process-narration"
                  >
                    <MarkdownMessage
                      v-if="useMarkdown(step.msg)"
                      class="atext"
                      :content="assistantVisibleText(step.msg.display_content)"
                      :project-id="projectId"
                      :session-id="sessionId"
                      @open-file="forwardOpenFile"
                    />
                    <div v-else class="atext">{{ assistantVisibleText(step.msg.display_content) }}</div>
                  </div>
                </template>
                <SubagentRunCard
                  v-else
                  variant="fold"
                  :title="subagentCardTitle(step.card)"
                  :status="step.card.status"
                  :status-label="subagentStateLabel(step.card.status)"
                  :preview="subagentLivePreview(step.card)"
                  @click="openSubagentDetail(step.card)"
                />
              </div>
            </div>
          </div>

          <!-- Still-running only: interrupted/done cards belong in「已处理」. -->
          <template v-if="!hideProcess">
            <SubagentRunCard
              v-for="card in pinnedOutsideFoldSubagentCards(turn)"
              :key="`outside-sub-${card.runId}`"
              variant="live"
              :title="subagentCardTitle(card)"
              :status="card.status"
              :status-label="subagentStateLabel(card.status)"
              :preview="subagentLivePreview(card)"
              @click="openSubagentDetail(card)"
            />
          </template>

          <template v-if="hideProcess">
            <template v-for="item in completedHideProcessTimeline(turn)" :key="item.key">
              <p
                v-if="item.kind === 'notice'"
                class="assistant-action-notice"
                data-testid="assistant-action-notice"
                role="status"
              >{{ item.text }}</p>
              <div
                v-else-if="item.kind === 'error'"
                class="agent-final"
                :data-message-id="item.msg.id"
              >
                <div class="atext err-text">{{ errorMessageText(item.msg) }}</div>
              </div>
              <div
                v-else
                class="agent-final"
                :class="{ 'is-review-ask': reviewAskId === item.msg.id }"
                :data-message-id="item.msg.id"
              >
                <div class="msg-block msg-block--agent">
                  <MarkdownMessage
                    v-if="
                      showAgentBubbleText(item.msg) &&
                      useMarkdown(item.msg) &&
                      assistantVisibleText(item.msg.display_content)
                    "
                    class="atext"
                    :class="{ 'atext--final-follow': item.finalIndex > 0 }"
                    :content="assistantVisibleText(item.msg.display_content)"
                    :interactive="linkWorkspacePaths"
                    :project-id="projectId"
                    :session-id="sessionId"
                    @open-file="forwardOpenFile"
                  />
                  <div
                    v-else-if="
                      showAgentBubbleText(item.msg) && assistantVisibleText(item.msg.display_content)
                    "
                    class="atext"
                    :class="{ 'atext--final-follow': item.finalIndex > 0 }"
                  >{{ assistantVisibleText(item.msg.display_content) }}</div>
                  <MessageUiSurface
                    v-if="uiBlock(item.msg) && !isInteractiveUiMessage(item.msg)"
                    :block="uiBlock(item.msg)!"
                    :readonly="readonly"
                    :project-id="projectId"
                    :session-id="sessionId"
                    @feedback="(value) => $emit('feedback', value)"
                    @open-file="forwardOpenFile"
                    @open-artifact="(path) => $emit('open-artifact', path)"
                  />
                  <div
                    v-if="item.finalIndex === turn.finalMsgs.length - 1 && (turn.finalCopyText || turnRunClock(turn))"
                    class="msg-actions msg-actions--start"
                    :class="{ 'is-revealed': isCopied(turn.id) || reviewAskId === item.msg.id || Boolean(reviewView(item.msg.id)) }"
                  >
                    <AtlasPopover v-if="turn.finalCopyText" variant="tooltip" :gap="6">
                      <template #trigger>
                        <button
                          type="button"
                          class="msg-copy"
                          :class="{ 'is-copied': isCopied(turn.id) }"
                          :aria-label="isCopied(turn.id) ? t('common.copied') : t('chat.copyMessage')"
                          @click="copyMessage(turn.id, turn.finalCopyText)"
                        >
                          <AtlasIcon :name="isCopied(turn.id) ? 'i-check' : 'i-copy'" size="sm" />
                        </button>
                      </template>
                      {{ isCopied(turn.id) ? t("common.copied") : t("common.copy") }}
                    </AtlasPopover>
                    <AtlasPopover v-if="canForkTurn(turn)" variant="tooltip" :gap="6">
                      <template #trigger>
                        <button
                          type="button"
                          class="msg-copy"
                          data-testid="fork-session"
                          :disabled="forking"
                          :aria-label="t('chat.fork.action')"
                          @click="$emit('fork-session', item.msg.id)"
                        >
                          <AtlasIcon name="i-fork" size="sm" />
                        </button>
                      </template>
                      {{ t("chat.fork.action") }}
                    </AtlasPopover>
                    <span v-if="canReviewTurn(turn)" class="msg-review-anchor">
                      <AtlasPopover variant="tooltip" :gap="6" :disabled="reviewAskId === item.msg.id">
                        <template #trigger>
                          <button
                            type="button"
                            class="msg-review"
                            data-testid="review-session"
                            :aria-expanded="reviewAskId === item.msg.id"
                            :aria-label="t('chat.review.actionHint')"
                            @pointerdown.stop
                            @click="toggleReviewAsk(item.msg.id)"
                          >
                            <AtlasIcon name="i-review" size="sm" />
                          </button>
                        </template>
                        {{ t("chat.review.actionHint") }}
                      </AtlasPopover>
                      <ReviewAsk
                        v-if="reviewAskId === item.msg.id"
                        @direct="beginReview(item.msg.id, '')"
                        @submit="beginReview(item.msg.id, $event)"
                        @close="reviewAskId = null"
                      />
                    </span>
                    <time
                      v-if="turnRunClock(turn)"
                      class="msg-run-time"
                      :datetime="turn.finishedAt"
                    >{{ turnRunClock(turn) }}</time>
                  </div>
                  <ReviewInline
                    v-if="reviewView(item.msg.id)"
                    :view="reviewView(item.msg.id)!"
                    :folded="chatTurns.at(-1)?.id !== turn.id && !reviewView(item.msg.id)!.querying"
                    :project-id="projectId"
                    :session-id="sessionId"
                    @cancel="reviewSession?.cancelReviewQuery()"
                    @stage="stageReviewSuggestions"
                  />
                </div>
              </div>
            </template>
          </template>
          <template v-else-if="turn.finalMsgs.length">
            <div
              v-for="(msg, idx) in turn.finalMsgs"
              :key="msg.id"
              class="agent-final"
              :class="{ 'is-review-ask': reviewAskId === msg.id }"
              :data-message-id="msg.id"
            >
              <div class="msg-block msg-block--agent">
                <MarkdownMessage
                  v-if="useMarkdown(msg) && assistantVisibleText(msg.display_content)"
                  class="atext"
                  :class="{ 'atext--final-follow': idx > 0 }"
                  :content="assistantVisibleText(msg.display_content)"
                  :interactive="linkWorkspacePaths"
                  :project-id="projectId"
                  :session-id="sessionId"
                  @open-file="forwardOpenFile"
                />
                <div
                  v-else-if="assistantVisibleText(msg.display_content)"
                  class="atext"
                  :class="{ 'atext--final-follow': idx > 0 }"
                >{{ assistantVisibleText(msg.display_content) }}</div>
                <MessageUiSurface
                  v-if="uiBlock(msg) && !isInteractiveUiMessage(msg)"
                  :block="uiBlock(msg)!"
                  :readonly="readonly"
                  :project-id="projectId"
                  :session-id="sessionId"
                  @feedback="(value) => $emit('feedback', value)"
                  @open-file="forwardOpenFile"
                  @open-artifact="(path) => $emit('open-artifact', path)"
                />
                <div
                  v-if="idx === turn.finalMsgs.length - 1 && (turn.finalCopyText || turnRunClock(turn))"
                  class="msg-actions msg-actions--start"
                  :class="{ 'is-revealed': isCopied(turn.id) || reviewAskId === msg.id || Boolean(reviewView(msg.id)) }"
                >
                  <AtlasPopover v-if="turn.finalCopyText" variant="tooltip" :gap="6">
                    <template #trigger>
                      <button
                        type="button"
                        class="msg-copy"
                        :class="{ 'is-copied': isCopied(turn.id) }"
                        :aria-label="isCopied(turn.id) ? t('common.copied') : t('chat.copyMessage')"
                        @click="copyMessage(turn.id, turn.finalCopyText)"
                      >
                        <AtlasIcon :name="isCopied(turn.id) ? 'i-check' : 'i-copy'" size="sm" />
                      </button>
                    </template>
                    {{ isCopied(turn.id) ? t("common.copied") : t("common.copy") }}
                  </AtlasPopover>
                  <AtlasPopover v-if="canForkTurn(turn)" variant="tooltip" :gap="6">
                    <template #trigger>
                      <button
                        type="button"
                        class="msg-copy"
                        data-testid="fork-session"
                        :disabled="forking"
                        :aria-label="t('chat.fork.action')"
                        @click="$emit('fork-session', msg.id)"
                      >
                        <AtlasIcon name="i-fork" size="sm" />
                      </button>
                    </template>
                    {{ t("chat.fork.action") }}
                  </AtlasPopover>
                  <span v-if="canReviewTurn(turn)" class="msg-review-anchor">
                    <AtlasPopover variant="tooltip" :gap="6" :disabled="reviewAskId === msg.id">
                      <template #trigger>
                        <button
                          type="button"
                          class="msg-review"
                          data-testid="review-session"
                          :aria-expanded="reviewAskId === msg.id"
                          :aria-label="t('chat.review.actionHint')"
                          @pointerdown.stop
                          @click="toggleReviewAsk(msg.id)"
                        >
                          <AtlasIcon name="i-review" size="sm" />
                        </button>
                      </template>
                      {{ t("chat.review.actionHint") }}
                    </AtlasPopover>
                    <ReviewAsk
                      v-if="reviewAskId === msg.id"
                      @direct="beginReview(msg.id, '')"
                      @submit="beginReview(msg.id, $event)"
                      @close="reviewAskId = null"
                    />
                  </span>
                  <time
                    v-if="turnRunClock(turn)"
                    class="msg-run-time"
                    :datetime="turn.finishedAt"
                  >{{ turnRunClock(turn) }}</time>
                </div>
                <ReviewInline
                  v-if="reviewView(msg.id)"
                  :view="reviewView(msg.id)!"
                  :folded="chatTurns.at(-1)?.id !== turn.id && !reviewView(msg.id)!.querying"
                  :project-id="projectId"
                  :session-id="sessionId"
                  @cancel="reviewSession?.cancelReviewQuery()"
                  @stage="stageReviewSuggestions"
                />
              </div>
            </div>
          </template>
          <template v-if="!hideProcess && turn.errorMsgs.length">
            <div
              v-for="errMsg in turn.errorMsgs"
              :key="`err-${errMsg.id}`"
              class="agent-final"
              :data-message-id="errMsg.id"
            >
              <div class="atext err-text">{{ errorMessageText(errMsg) }}</div>
            </div>
          </template>

          <!-- Successful inline UI blocks (e.g. smiles_draw molecule, historical cards): after final answer, outside fold -->
          <div
            v-for="msg in turn.displayUiMsgs"
            :key="`display-ui-${msg.id}`"
            class="display-ui-block"
          >
            <MessageUiSurface
              v-if="uiBlock(msg)"
              :block="uiBlock(msg)!"
              :readonly="readonly"
              :project-id="projectId"
              :session-id="sessionId"
              @feedback="(value) => $emit('feedback', value)"
              @open-file="forwardOpenFile"
              @open-artifact="(path) => $emit('open-artifact', path)"
            />
          </div>
          <ContinueRail
            v-if="!readonly && turn.continueRail && turn.id === continueRailTurnId"
            :rail="turn.continueRail"
            @pick="onContinueRailPick"
          />
          <time
            v-if="!turn.finalMsgs.length && turnRunClock(turn)"
            class="msg-run-time msg-run-time--solo"
            :datetime="turn.finishedAt"
          >{{ turnRunClock(turn) }}</time>
          <p
            v-if="turn.feedbackSkipped"
            class="assistant-action-notice"
            data-testid="feedback-skipped-notice"
            role="status"
          >{{ t("chat.ui.formSkipped") }}</p>
          <p
            v-if="turnOutcome && !showComposerDock && chatTurns[chatTurns.length - 1]?.id === turn.id"
            class="turn-outcome"
            :data-tone="turnOutcome.tone"
            role="status"
            @click.stop
          >
            <span>{{ t(`runtime.outcome.${turnOutcome.key}`) }}</span>
          </p>
        </div>
      </template>
      <p
        v-if="turnOutcome && !showComposerDock && chatTurns[chatTurns.length - 1]?.role === 'user'"
        class="turn-outcome"
        :data-tone="turnOutcome.tone"
        role="status"
      >
        <span>{{ t(`runtime.outcome.${turnOutcome.key}`) }}</span>
      </p>
      <!-- No live agent turn yet (just sent) — still show thinking cue (must be
           a centered column peer of .turn in assistant focus layout). -->
      <div
        v-if="(liveStatusHint || emptyTurnThinking) && !hasLiveAgentTurn"
        class="turn agent thinking-turn"
      >
        <div v-if="emptyTurnThinking" class="trace">
          <button
            type="button"
            class="trace-sum"
            :class="{ 'is-static': !traceHasBody(emptyTurnThinking) }"
            @click="traceHasBody(emptyTurnThinking) && toggleTrace(emptyTurnThinking)"
          >
            <AtlasIcon class="trace-ic" :name="traceIcon(emptyTurnThinking)" size="sm" />
            <span class="trace-title">{{ traceTitle(emptyTurnThinking) }}</span>
            <span v-if="isTraceRunning(emptyTurnThinking)" class="trace-run">
              <i class="dot" />{{ t("chat.trace.running") }}
            </span>
            <AtlasIcon
              v-if="traceHasBody(emptyTurnThinking)"
              class="trace-chev"
              :class="{ open: isTraceOpen(emptyTurnThinking) }"
              name="i-chevron"
              size="sm"
            />
          </button>
          <div
            v-if="isTraceOpen(emptyTurnThinking) && traceBody(emptyTurnThinking)"
            class="trace-body trace-body--thinking"
            :class="{ 'trace-body--follow': isTraceRunning(emptyTurnThinking) }"
          >{{
            traceBody(emptyTurnThinking)
          }}</div>
        </div>
        <p
          v-if="liveStatusHint"
          class="thinking-hint"
          :class="{ 'thinking-hint--bubble': hideProcess }"
          aria-live="polite"
          :aria-label="liveStatusHint"
        >
          <span class="thinking-label">{{ liveStatusHint }}</span>
          <span class="thinking-dots" aria-hidden="true">
            <i
              v-for="i in 3"
              :key="i"
              class="thinking-dot"
              :style="{ animationDelay: `${(i - 1) * 0.16}s` }"
            />
          </span>
        </p>
      </div>
      <div
        v-if="showComposerDock"
        class="composer-dock"
      >
        <div class="composer-dock-col">
          <PermissionBubble
            v-if="pendingPermission && !dockPermissionAboveComposer"
            :request="pendingPermission"
            :queue-count="pendingPermissionCount"
            @respond="(ok, remember) => $emit('permission', ok, remember)"
            @timeout="$emit('permission-timeout')"
            @details-toggle="(open) => { if (open) scrollToBottom(true); }"
          />
          <MessageUiSurface
            v-if="pendingFeedbackMessage && uiBlock(pendingFeedbackMessage)"
            :key="pendingFeedbackMessage.id"
            variant="dock"
            :block="uiBlock(pendingFeedbackMessage)!"
            :project-id="projectId"
            :session-id="sessionId"
            @feedback="(value) => $emit('feedback', value)"
            @open-file="forwardOpenFile"
            @open-artifact="(path) => $emit('open-artifact', path)"
          />
          <p
            v-if="turnOutcome"
            class="turn-outcome"
            :data-tone="turnOutcome.tone"
            role="status"
          >
            <span>{{ t(`runtime.outcome.${turnOutcome.key}`) }}</span>
          </p>
        </div>
      </div>
      <!-- Embedded panels (e.g. review suggestions) stay in the scroll flow after turns. -->
      <slot name="after-turns" />
      <div v-if="messages.length" ref="bottomAnchorRef" class="chat-scroll-anchor" aria-hidden="true" />
      </div>
      </main>

      <ChatMessageNav
        v-if="showMessageRail"
        :items="userNavItems"
        :active-id="activeUserMessageId"
        variant="rail"
        @navigate="scrollToMessage"
      />

      <Transition name="scroll-bottom-btn">
        <button
          v-if="showScrollToBottom"
          type="button"
          class="scroll-to-bottom-btn"
          :aria-label="t('chat.backToBottom')"
          :title="t('chat.backToBottom')"
          @click="handleScrollToBottomClick"
        >
          <AtlasIcon name="i-chevron" size="sm" />
        </button>
      </Transition>
    </div>

    <slot v-if="readonly" name="footer" />
    <slot name="above-composer" />
    <ChatComposer
      v-if="composerEnabled && !readonly"
      ref="composerHostRef"
      :model-value="modelValue"
      :project-id="projectId"
      :session-id="sessionId"
      :composer-hint="composerHint"
      :composer-extras="composerExtras"
      :composer-attachments="composerAttachments"
      :placeholder="placeholder"
      :history-loading="historyLoading"
      :querying="Boolean(querying)"
      :cancelling="cancelling"
      :readonly="readonly"
      :hide-process="hideProcess"
      :review-querying="reviewQuerying"
      :editing-user="Boolean(editingUserId)"
      :waiting-for-assistant-choice="waitingForAssistantChoice"
      :hero-empty="isHeroEmpty"
      :dock-permission-above-composer="dockPermissionAboveComposer"
      :pending-permission="pendingPermission"
      :pending-permission-count="pendingPermissionCount"
      :turn-outcome="turnOutcome"
      :todos="todos"
      :queue-enabled="queueEnabled"
      :queued-messages="queuedMessages"
      :queue-busy-ids="queueBusyIds"
      :has-open-chem-file-listener="hasOpenChemFileListener"
      @update:model-value="(value) => emit('update:modelValue', value)"
      @send="handleComposerSend"
      @cancel="emit('cancel')"
      @permission="(ok, remember) => emit('permission', ok, remember)"
      @permission-timeout="emit('permission-timeout')"
      @slash-command="(cmd) => emit('slash-command', cmd)"
      @open-file="(path) => emit('open-file', path)"
      @open-chem-file="(path) => emit('open-chem-file', path)"
      @workspace-file-uploaded="(path) => emit('workspace-file-uploaded', path)"
      @queue-send="(id) => emit('queue-send', id)"
      @queue-edit="(id, content) => emit('queue-edit', id, content)"
      @queue-delete="(id) => emit('queue-delete', id)"
    >
      <template v-if="$slots['composer-left']" #composer-left>
        <slot name="composer-left" />
      </template>
      <template v-if="$slots['composer-toolbar']" #composer-toolbar>
        <slot name="composer-toolbar" />
      </template>
    </ChatComposer>
    <div
      v-if="composerEnabled && !readonly"
      class="chat-hero-floor"
      :class="{ 'is-active': isHeroEmpty }"
      aria-hidden="true"
    />

    <SubagentDetailDialog
      :open="subagentDetailOpen"
      :card="subagentDetailCard"
      :title="subagentDetailCard ? subagentCardTitle(subagentDetailCard) : t('chat.subagent.fallbackName')"
      :live-steps="subagentDetailLiveSteps"
      :querying="querying"
      :waiting-for-assistant-choice="waitingForAssistantChoice"
      :link-workspace-paths="linkWorkspacePaths"
      :project-id="projectId"
      :session-id="sessionId"
      @close="closeSubagentDetail"
      @open-file="forwardOpenFile"
    />
    <AtlasAlertDialog
      :open="replaceConfirmOpen"
      :title="t('chat.replaceTurn.confirmTitle')"
      :status="replaceConfirmShowsActive ? 'danger' : 'warning'"
      :confirm-variant="replaceConfirmShowsActive ? 'danger' : 'primary'"
      :confirm-label="
        replaceConfirmShowsActive
          ? t('chat.replaceTurn.confirmCancelAndResend')
          : t('chat.replaceTurn.confirmResend')
      "
      :cancel-label="t('common.cancel')"
      :dismissible="true"
      @confirm="confirmReplaceEdit"
      @cancel="cancelReplaceConfirm"
    >
      <p>
        {{
          replaceConfirmShowsActive
            ? t("chat.replaceTurn.confirmActiveBody")
            : t("chat.replaceTurn.confirmBody")
        }}
      </p>
    </AtlasAlertDialog>
    <SelectionQuoteBar
      v-if="quoteBar"
      :top="quoteBar.top"
      :left="quoteBar.left"
      @quote="commitQuote"
    />
  </section>
</template>

<script setup lang="ts">
import { computed, getCurrentInstance, inject, nextTick, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import type { ComponentPublicInstance } from "vue";
import { t } from "@/i18n";
import { formatRunClock, formatRunDuration } from "@/lib/formatTime";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasAlertDialog from "@/components/feedback/AtlasAlertDialog.vue";
import AtlasPopover from "@/components/common/AtlasPopover.vue";
import ReviewAsk from "@/components/ReviewAsk.vue";
import ReviewInline from "@/components/ReviewInline.vue";
import { reviewSessionKey } from "@/composables/reviewContext";
import { formatReviewForward } from "@/composables/useReviewSession";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import SubagentRunCard from "@/components/SubagentRunCard.vue";
import ChatMessageNav from "@/components/ChatMessageNav.vue";
import ImageGenerationCard from "@/components/ImageGenerationCard.vue";
import ChatAttachmentStrip from "@/components/ChatAttachmentStrip.vue";
import MessageUiSurface from "@/components/MessageUiSurface.vue";
import ContinueRail from "@/components/ContinueRail.vue";
import ComposerInlineChip from "@/components/ComposerInlineChip.vue";
import PluginPackIcon from "@/components/PluginPackIcon.vue";
import MarkdownMessage from "@/components/MarkdownMessage.vue";
import PermissionBubble from "@/components/PermissionBubble.vue";
import SelectionQuoteBar from "@/components/SelectionQuoteBar.vue";
import CollapsibleUserBubble from "@/components/CollapsibleUserBubble.vue";
import type { SlashCommand } from "@/components/ComposerSlashMenu.vue";
import type { WorkspaceAttachmentRef } from "@/composables/useComposerWorkspaceFiles";
import type { ComposerContext } from "@/composables/useComposerContext";
import { resolvedTheme } from "@/composables/useThemePreferences";
import { fileBasename } from "@/composables/filePathChip";
import { useSelectionQuote } from "@/composables/useSelectionQuote";
import {
  fileQuoteChipText,
  isMessageQuote,
  type FileQuote,
  type QuoteSource,
} from "@/lib/selectionQuote";
import {
  formatToolDisplayName,
  isDelegationToolName,
  isSilentStatusTool,
  resolveDisplayToolName,
  toolNowLabel,
} from "@/lib/toolDisplay";
import { apiFetch } from "@/api/client";
import { presentTurnOutcome } from "@/lib/sessionActivity";
import { useSessionActivity } from "@/composables/useSessionActivity";
import { feedbackReplyAsUserText } from "@/lib/chatUiKind";
import {
  isImageGenTrace,
  isPendingToolCall,
  isTraceStepRunning,
  isUnresolvedToolCall,
  liveHasInProgressTool,
  resolvedToolCallIds,
} from "@/lib/toolTrace";
import { isThinkingTrace, liveThinkingTrace } from "@/lib/thinkingTrace";
import { useAuthStore } from "@/stores/auth";
import { useChatStore } from "@/stores/chat";
import type { TodoItem } from "@/composables/useTodos";
import type {
  DisplayMessage,
  PermissionRemember,
  PermissionRequestPayload,
} from "@/types/message";
import type { ReplaceTurnPreviewData } from "@/lib/sessionCommands";
import type { QueuedMessageItem, SubagentRunState } from "@/types/stream";
import { copyTextToClipboard } from "@/utils/clipboard";
import {
  mentionIconUrl,
  openableMentionPath,
  userMessageNavText,
  type UserMessageMention,
} from "@/lib/userMessageDisplay";
import ChatComposer from "./chat/ChatComposer.vue";
import SubagentDetailDialog from "./chat/SubagentDetailDialog.vue";
import { useChatScrolling } from "./chat/useChatScrolling";
import {
  assistantVisibleText,
  buildChatTurns,
  buildCompletedHideProcessTimeline,
  buildLiveTimeline,
  buildProcessTimeline,
  buildSubagentCardsByTurnId,
  errorMessageText,
  getUserMessagePeek,
  getUserMessagePreview,
  isDegradedTrace,
  isErrorTrace,
  isInteractiveUiMessage,
  isSubagentCardActive,
  isSubagentDelegationTrace,
  isTodoWriteTrace,
  isUnstartedFailedSubagentCard,
  messageAttachments,
  normalizeSubagentStatus,
  parseMessageTime,
  renderKind as classifyMessageKind,
  subagentLivePreview,
  subagentStateLabel,
  traceBody,
  traceHasBody,
  traceIcon as resolveTraceIcon,
  traceSummary,
  traceTitle as resolveTraceTitle,
  uiBlock,
  useMarkdown,
  userMentionIcon,
  type AgentChatTurn,
  type ChatTurn,
  type CompletedHideProcessItem,
  type LiveTimelineItem,
  type ProcessTimelineItem,
  type SubagentCard,
  type TurnSelection,
  type UserChatTurn,
} from "./chat/chatTurnHelpers";

export type { TurnSelection };

const props = withDefaults(
  defineProps<{
    messages: DisplayMessage[];
    forking?: boolean;
    /** Hide “branch to new chat” on answer actions (embedded review). */
    forkEnabled?: boolean;
    pendingPermission: PermissionRequestPayload | null;
    pendingPermissionCount?: number;
    modelValue: string;
    composerHint?: string;
    welcomeMessage?: string;
    querying?: boolean;
    cancelling?: boolean;
    /** True while session history is still hydrating over WebSocket. */
    historyLoading?: boolean;
    historyHasMore?: boolean;
    historyLoadingOlder?: boolean;
    projectId?: string | null;
    sessionId?: string | null;
    linkWorkspacePaths?: boolean;
    todos?: TodoItem[];
    todosLoading?: boolean;
    todosError?: string;
    queueEnabled?: boolean;
    queuedMessages?: QueuedMessageItem[];
    queueBusyIds?: string[];
    messageNavVariant?: "dropdown" | "rail";
    /** Parent shell already renders the pane title (e.g. portal bench). */
    hideHead?: boolean;
    composerEnabled?: boolean;
    /** Override empty-state copy (embedded panels such as research review). */
    emptyTitle?: string;
    emptySubtitle?: string;
    /** Mentions / slash / draft enhance (default on). */
    composerExtras?: boolean;
    /** Image attachments (default on). */
    composerAttachments?: boolean;
    /** Override composer placeholder when set. */
    placeholder?: string;
    /**
     * Embedded panels (e.g. research review) keep their own WS/stream state and must not
     * read the main chat store for thinking / tool / in-flight stream hints.
     */
    streamingReasoning?: string;
    streamingReasoningDone?: boolean;
    streamingReasoningItemId?: string | null;
    inFlightStreamId?: string | null;
    subagentRuns?: Record<string, SubagentRunState>;
    queryStatus?: { phase: string; iteration: number; toolName: string } | null;
    /** Frozen transcript (snapshot): answers only — no composer, process fold or follow-ups. */
    readonly?: boolean;
    /**
     * Pure chat-bubble mode (Personal Assistant): hide thinking/tool/subagent traces
     * and the「已处理」fold, surface every non-empty LLM output as its own bubble,
     * and show a bubbled loading indicator for thinking / tool actions.
     */
    hideProcess?: boolean;
    attachmentUrl?: ((assetId: string) => Promise<string>) | null;
    /** Preview replacement target/version before submitting an edited latest user turn. */
    previewReplaceTurn?: ((messageId: string) => Promise<ReplaceTurnPreviewData | null>) | null;
    /**
     * Per-row checkboxes (snapshot picking). `groupOf` maps a row's first message id to the
     * id it is picked by; rows sharing an id share one checkbox, shown on the first row.
     */
    selection?: TurnSelection | null;
  }>(),
  {
    pendingPermissionCount: 1,
    cancelling: false,
    historyLoading: false,
    historyHasMore: false,
    historyLoadingOlder: false,
    linkWorkspacePaths: true,
    messageNavVariant: "dropdown",
    hideHead: false,
    composerEnabled: true,
    emptyTitle: "",
    emptySubtitle: "",
    composerExtras: true,
    composerAttachments: true,
    placeholder: "",
    forkEnabled: true,
    streamingReasoning: undefined,
    streamingReasoningDone: undefined,
    streamingReasoningItemId: undefined,
    inFlightStreamId: undefined,
    subagentRuns: undefined,
    queryStatus: undefined,
    readonly: false,
    hideProcess: false,
    queueEnabled: false,
    attachmentUrl: null,
    previewReplaceTurn: null,
    selection: null,
  },
);

const emit = defineEmits<{
  "update:modelValue": [value: string];
  /** Command-only turns omit this so `/mcp off` is not painted as a user bubble. */
  send: [context: ComposerContext, attachments: WorkspaceAttachmentRef[], text?: string];
  "replace-turn": [
    messageId: string,
    content: string,
    preview?: ReplaceTurnPreviewData | null,
  ];
  "fork-session": [messageId: string];
  "forward-review": [text: string];
  cancel: [];
  feedback: [value: string];
  permission: [decision: boolean, remember: PermissionRemember];
  "permission-timeout": [];
  "slash-command": [command: SlashCommand];
  /** Workspace file path (file tree / markdown chip) — open under「文件」. */
  "open-file": [path: string];
  /** Chemical structure thumbnail card click — reopen in structure editor when available. */
  "open-chem-file": [path: string];
  /** Session artifact index entry — open under「产物」. */
  "open-artifact": [path: string];
  "load-older": [];
  "hydrate-details": [msg: DisplayMessage];
  "workspace-file-uploaded": [path: string];
  "queue-send": [itemId: string];
  "queue-edit": [itemId: string, content: string];
  "queue-delete": [itemId: string];
}>();

const listRef = ref<HTMLElement | null>(null);
const bottomAnchorRef = ref<HTMLElement | null>(null);
const composerHostRef = ref<InstanceType<typeof ChatComposer> | null>(null);
const panelInstance = getCurrentInstance();
const hasOpenChemFileListener = computed(() => {
  const listeners = panelInstance?.vnode.props as Record<string, unknown> | null | undefined;
  return typeof listeners?.onOpenChemFile === "function";
});

function resolveAgentQuoteSource(el: Element): QuoteSource | null {
  if (el.closest(".msg-block--user, [data-is-user='true']")) return null;
  if (el.closest(".msg-block--agent")) return { kind: "message" };
  return null;
}

const { quoteBar, commitQuote } = useSelectionQuote({
  root: listRef,
  resolve: resolveAgentQuoteSource,
});

const chatStore = useChatStore();
const auth = useAuthStore();

/** Prefer explicit embedded-panel stream state over the main chat store. */
const liveStreamingReasoning = computed(() =>
  props.streamingReasoning !== undefined
    ? props.streamingReasoning
    : props.readonly
      ? ""
      : chatStore.streamingReasoning,
);
const liveStreamingReasoningDone = computed(() =>
  props.streamingReasoningDone !== undefined
    ? Boolean(props.streamingReasoningDone)
    : props.readonly
      ? false
      : chatStore.streamingReasoningDone,
);
const liveStreamingReasoningItemId = computed(() =>
  props.streamingReasoningItemId !== undefined
    ? props.streamingReasoningItemId
    : props.readonly
      ? null
      : chatStore.streamingReasoningItemId,
);
const liveInFlightStreamId = computed(() =>
  props.inFlightStreamId !== undefined
    ? props.inFlightStreamId
    : props.readonly
      ? null
      : chatStore.inFlightStreamId,
);
const liveSubagentRuns = computed<Record<string, SubagentRunState>>(() =>
  props.subagentRuns !== undefined
    ? props.subagentRuns
    : props.readonly
      ? {}
      : chatStore.subagentRuns,
);
const liveQueryStatus = computed(() =>
  props.queryStatus !== undefined
    ? props.queryStatus
    : props.readonly
      ? null
      : chatStore.queryStatus,
);

const sessionActivityId = computed(() => props.sessionId ?? null);
const sessionQuerying = computed(() => Boolean(props.querying));
const waitingForAssistantChoice = computed(() => props.pendingPermission?.timeout_seconds === null);
const { activity: sessionActivity, refresh: refreshSessionActivity } = useSessionActivity(
  sessionActivityId,
  sessionQuerying,
);
watch(
  () => chatStore.connected,
  (connected) => {
    if (connected) void refreshSessionActivity();
  },
);

const lastMessageId = computed(() => props.messages[props.messages.length - 1]?.id);
const resolvedCallIds = computed(() => resolvedToolCallIds(props.messages));

function renderKind(msg: DisplayMessage) {
  return classifyMessageKind(msg, { querying: props.querying, resolvedCallIds: resolvedCallIds.value });
}

function traceTitle(msg: DisplayMessage): string {
  return resolveTraceTitle(msg, resolvedCallIds.value);
}

function traceIcon(msg: DisplayMessage): string {
  return resolveTraceIcon(msg, resolvedCallIds.value);
}

function isTraceRunning(msg: DisplayMessage): boolean {
  if (waitingForAssistantChoice.value) return false;
  return isTraceStepRunning(msg, {
    querying: props.querying,
    lastMessageId: lastMessageId.value,
    resolvedCallIds: resolvedCallIds.value,
  });
}

// Manual expand/collapse overrides; absent → open only while that step is running.
const traceOverride = reactive(new Map<string, boolean>());
function isTraceOpen(msg: DisplayMessage): boolean {
  const override = traceOverride.get(msg.id);
  if (override !== undefined) return override;
  return isTraceRunning(msg) && Boolean(traceBody(msg));
}
function toggleTrace(msg: DisplayMessage) {
  const next = !isTraceOpen(msg);
  traceOverride.set(msg.id, next);
  if (next) emit("hydrate-details", msg);
}

const copiedIds = reactive(new Set<string>());
const copiedTimers = new Map<string, number>();

function isCopied(id: string): boolean {
  return copiedIds.has(id);
}

function onUserMentionOpen(mention: UserMessageMention) {
  const path = openableMentionPath(mention);
  if (path) emit("open-file", path);
}

function onQuoteChipActivate(quote: FileQuote) {
  if (isMessageQuote(quote)) return;
  emit("open-file", quote.path);
}

/** Markdown chip emits `{ path }`; chat_ui files emit a bare path string. */
function forwardOpenFile(payload: { path?: string } | string | undefined) {
  const path = typeof payload === "string" ? payload : payload?.path;
  if (path) emit("open-file", path);
}

async function copyMessage(id: string, text: string) {
  const value = text.trim();
  if (!value) return;
  const ok = await copyTextToClipboard(value);
  if (!ok) return;
  copiedIds.add(id);
  const prev = copiedTimers.get(id);
  if (prev !== undefined) window.clearTimeout(prev);
  copiedTimers.set(
    id,
    window.setTimeout(() => {
      copiedIds.delete(id);
      copiedTimers.delete(id);
    }, 1400),
  );
}

function turnFirstMessageId(turn: ChatTurn): string {
  return turn.role === "user" ? turn.msg.id : (turn.messages[0]?.id ?? "");
}
function turnGroup(turn: ChatTurn): string | null {
  return props.selection?.groupOf(turnFirstMessageId(turn)) ?? null;
}
function showTurnCheck(turn: ChatTurn): boolean {
  const group = turnGroup(turn);
  return group !== null && group === turnFirstMessageId(turn);
}
function turnSelectable(turn: ChatTurn): boolean {
  const group = turnGroup(turn);
  return group !== null && !!props.selection?.enabled(group);
}
function turnChecked(turn: ChatTurn): boolean {
  const group = turnGroup(turn);
  return group !== null && !!props.selection?.checked(group);
}
function turnSelectClass(turn: ChatTurn): Record<string, boolean> {
  if (!props.selection || turnGroup(turn) === null) return {};
  return {
    "turn--selectable": turnSelectable(turn),
    "turn--unselectable": !turnSelectable(turn),
    "turn--checked": turnChecked(turn),
  };
}
function toggleTurn(turn: ChatTurn): void {
  const group = turnGroup(turn);
  if (group !== null && turnSelectable(turn)) props.selection?.toggle(group);
}

const expandedUserBubbles = ref(new Set<string>());
const collapsibleUserBubbles = ref(new Set<string>());

function setUserBubbleExpanded(id: string, expanded: boolean): void {
  const next = new Set(expandedUserBubbles.value);
  if (expanded) next.add(id);
  else next.delete(id);
  expandedUserBubbles.value = next;
}
function toggleUserBubbleExpanded(id: string): void {
  setUserBubbleExpanded(id, !expandedUserBubbles.value.has(id));
}
function setUserBubbleCollapsible(id: string, collapsible: boolean): void {
  const next = new Set(collapsibleUserBubbles.value);
  if (collapsible) next.add(id);
  else next.delete(id);
  collapsibleUserBubbles.value = next;
  if (!collapsible && expandedUserBubbles.value.has(id)) {
    setUserBubbleExpanded(id, false);
  }
}
watch(
  () => props.sessionId,
  () => {
    expandedUserBubbles.value = new Set();
    collapsibleUserBubbles.value = new Set();
  },
);

const chatTurns = computed((): ChatTurn[] =>
  buildChatTurns({
    messages: props.messages,
    querying: Boolean(props.querying),
    hideProcess: props.hideProcess,
    resolvedCallIds: resolvedCallIds.value,
    liveStreamingReasoning: liveStreamingReasoning.value,
    liveStreamingReasoningDone: liveStreamingReasoningDone.value,
    liveStreamingReasoningItemId: liveStreamingReasoningItemId.value,
    liveSubagentRuns: liveSubagentRuns.value,
  }),
);

const continueRailTurnId = computed<string | null>(() => {
  const last = chatTurns.value[chatTurns.value.length - 1];
  return last?.role === "agent" && last.continueRail ? last.id : null;
});

function showAgentBubbleText(msg: DisplayMessage): boolean {
  return !(msg.message_type === "tool_result" && Boolean(uiBlock(msg)));
}

/** Latest unanswered ask_user / legacy feedback card — pinned above composer. */
const pendingFeedbackMessage = computed((): DisplayMessage | null => {
  if (props.readonly) return null;
  const last = chatTurns.value.at(-1);
  if (last?.role !== "agent" || last.feedbackAnswer) return null;
  return last.interactiveUiMsgs.at(-1) ?? null;
});

const dockPermissionAboveComposer = computed(() => {
  const tool = props.pendingPermission?.tool_name;
  return (
    Boolean(props.pendingPermission) &&
    (tool === "project_create" || tool === "project_dispatch") &&
    props.composerEnabled &&
    !props.readonly
  );
});

const showComposerDock = computed(
  () =>
    (Boolean(props.pendingPermission) && !dockPermissionAboveComposer.value) ||
    Boolean(pendingFeedbackMessage.value),
);

/** Settled status of this session, drawn once under the last reply. */
const turnOutcome = computed(() => {
  if (props.readonly) return null;
  if (waitingForAssistantChoice.value) return { tone: "wait", key: "needsConfirmation" } as const;
  const pending = pendingFeedbackMessage.value;
  return presentTurnOutcome({
    querying: Boolean(props.querying),
    pendingPermission: Boolean(props.pendingPermission),
    pendingUiKind: pending ? (uiBlock(pending)?.kind ?? null) : null,
    activity: sessionActivity.value,
    hasTranscript: props.messages.length > 0,
  });
});

const reviewSession = inject(reviewSessionKey, null);
const reviewQuerying = computed(() => Boolean(reviewSession?.querying.value));
const reviewAskId = ref<string | null>(null);

function toggleReviewAsk(messageId: string) {
  reviewAskId.value = reviewAskId.value === messageId ? null : messageId;
}
function beginReview(messageId: string, focus: string) {
  reviewAskId.value = null;
  if (hasFinishedReview(messageId)) return;
  void reviewSession?.startReview(messageId, focus);
}
function reviewView(messageId: string) {
  return reviewSession?.viewFor(messageId) ?? null;
}
function stageReviewSuggestions(texts: string[]) {
  const value = formatReviewForward(texts);
  if (value) composerHostRef.value?.appendDraftText(value);
}
function onContinueRailPick(value: string) {
  composerHostRef.value?.appendDraftText(value);
}
function hasFinishedReview(messageId: string): boolean {
  const view = reviewView(messageId);
  if (!view || view.querying) return false;
  return Boolean(view.body.trim() || view.suggestions.length);
}
function canForkTurn(turn: AgentChatTurn): boolean {
  if (reviewQuerying.value) return false;
  const lastId = chatTurns.value.at(-1)?.id;
  const pendingId = pendingFeedbackMessage.value?.id;
  const holdsPendingCard = Boolean(pendingId && turn.messages.some((msg) => msg.id === pendingId));
  const tailWaiting = turn.id === lastId && sessionActivity.value === "needs_answer";
  return (
    props.forkEnabled !== false &&
    !props.readonly &&
    !props.selection &&
    props.composerEnabled &&
    !props.querying &&
    !props.pendingPermission &&
    !props.historyLoading &&
    !holdsPendingCard &&
    !tailWaiting &&
    !turn.isLive &&
    Boolean(turn.finalMsg && !turn.finalMsg.is_error) &&
    !["running", "needs_auth"].includes(sessionActivity.value) &&
    !(turn.id === lastId && ["failed", "cancelled", "interrupted"].includes(sessionActivity.value))
  );
}
function canReviewTurn(turn: AgentChatTurn): boolean {
  if (!reviewSession) return false;
  const last = chatTurns.value.at(-1);
  if (!last || last.id !== turn.id) return false;
  if (!canForkTurn(turn)) return false;
  const anchorId = turn.finalMsgs.at(-1)?.id;
  return !anchorId || !hasFinishedReview(anchorId);
}

const agentNameById = ref(new Map<string, string>());
const subagentDetailOpen = ref(false);
const subagentDetailRunId = ref<string | null>(null);

async function loadAgentNames() {
  try {
    const res = await apiFetch("/api/agents");
    if (!res.ok) return;
    const data = (await res.json()) as { agents?: Array<{ agent_id: string; name: string }> };
    const map = new Map<string, string>();
    for (const agent of data.agents || []) {
      if (agent.agent_id && agent.name) map.set(agent.agent_id, agent.name);
    }
    agentNameById.value = map;
  } catch {
    // Name lookup is best-effort; cards fall back to agent_id.
  }
}

function subagentCardTitle(card: SubagentCard): string {
  return (
    card.agentName ||
    agentNameById.value.get(card.agentId) ||
    card.agentId ||
    t("chat.subagent.fallbackName")
  );
}

const subagentCardsByTurnId = computed(() =>
  buildSubagentCardsByTurnId(chatTurns.value, liveSubagentRuns.value, resolvedCallIds.value),
);

const subagentDetailCard = computed((): SubagentCard | null => {
  const runId = subagentDetailRunId.value;
  if (!runId) return null;
  for (const cards of subagentCardsByTurnId.value.values()) {
    const found = cards.find((card) => card.runId === runId);
    if (found) return found;
  }
  return null;
});

const subagentDetailLiveSteps = computed((): DisplayMessage[] => {
  const runId = subagentDetailRunId.value;
  return runId ? (liveSubagentRuns.value[runId]?.messages ?? []) : [];
});

function openSubagentDetail(card: SubagentCard) {
  subagentDetailRunId.value = card.runId;
  subagentDetailOpen.value = true;
}

function closeSubagentDetail() {
  subagentDetailOpen.value = false;
  subagentDetailRunId.value = null;
}

function displayedSubagentCards(turn: ChatTurn): SubagentCard[] {
  const cards = subagentCardsByTurnId.value.get(turn.id) ?? [];
  const sorted = [...cards].sort((a, b) => a.anchorIndex - b.anchorIndex);
  const hasRealRunForAgent = new Set(
    sorted
      .filter((card) => card.runId.startsWith("run_") && card.agentId)
      .map((card) => card.agentId),
  );
  return sorted.filter((card) => {
    if (isUnstartedFailedSubagentCard(card)) return false;
    if (!card.runId.startsWith("run_") && card.agentId && hasRealRunForAgent.has(card.agentId)) {
      return false;
    }
    return true;
  });
}

function foldedSubagentCards(turn: ChatTurn): SubagentCard[] {
  return displayedSubagentCards(turn).filter((card) => !isSubagentCardActive(card));
}

function activeSubagentCards(turn: ChatTurn): SubagentCard[] {
  return displayedSubagentCards(turn).filter((card) => isSubagentCardActive(card));
}

const hasLiveAgentTurn = computed(() =>
  chatTurns.value.some((turn) => turn.role === "agent" && turn.isLive),
);

function pinnedOutsideFoldSubagentCards(turn: ChatTurn): SubagentCard[] {
  if (turn.role !== "agent" || turn.isLive) return [];
  if (hasLiveAgentTurn.value) return [];
  return activeSubagentCards(turn);
}

function promotedActiveSubagentCards(liveTurn: AgentChatTurn): SubagentCard[] {
  const seen = new Set(activeSubagentCards(liveTurn).map((card) => card.runId));
  const out: SubagentCard[] = [];
  for (const turn of chatTurns.value) {
    if (turn.role !== "agent" || turn.isLive || turn.id === liveTurn.id) continue;
    for (const card of activeSubagentCards(turn)) {
      if (seen.has(card.runId)) continue;
      seen.add(card.runId);
      out.push(card);
    }
  }
  return out;
}

function processTimeline(turn: AgentChatTurn): ProcessTimelineItem[] {
  return buildProcessTimeline(turn, foldedSubagentCards(turn));
}

function completedHideProcessTimeline(turn: AgentChatTurn): CompletedHideProcessItem[] {
  return buildCompletedHideProcessTimeline(turn, {
    querying: props.querying,
    resolvedCallIds: resolvedCallIds.value,
  });
}

function liveTimeline(turn: AgentChatTurn): LiveTimelineItem[] {
  return buildLiveTimeline(turn, {
    hideProcess: props.hideProcess,
    cards: [...displayedSubagentCards(turn), ...promotedActiveSubagentCards(turn)],
    renderCtx: { querying: props.querying, resolvedCallIds: resolvedCallIds.value },
  });
}

const userNavItems = computed(() => {
  let index = 0;
  return chatTurns.value
    .filter((turn): turn is UserChatTurn => turn.role === "user")
    .map((turn) => {
      index += 1;
      const text = userMessageNavText(turn.projection) || turn.copyText || "";
      return {
        id: turn.msg.id,
        index,
        preview: getUserMessagePreview(text),
        detail: getUserMessagePeek(text),
        createdAt: turn.msg.created_at,
      };
    });
});

const showMessageRail = computed(
  () => props.messageNavVariant === "rail" && userNavItems.value.length >= 4,
);

const {
  shade,
  activeUserMessageId,
  showScrollToBottom,
  onScroll,
  onWheel,
  onTouchStart,
  onTouchMove,
  requestOlder,
  scrollToBottom,
  scrollToMessage,
  handleScrollToBottomClick,
  setupScrollSpy,
  cancelOlderRestore,
  hasOlderScrollAnchor,
} = useChatScrolling({
  listRef,
  messages: computed(() => props.messages),
  historyLoading: computed(() => props.historyLoading),
  historyLoadingOlder: computed(() => props.historyLoadingOlder),
  historyHasMore: computed(() => props.historyHasMore),
  userNavItems,
  onLoadOlder: () => emit("load-older"),
});

const processOverride = reactive(new Map<string, boolean>());
function isProcessOpen(turn: AgentChatTurn): boolean {
  return processOverride.get(turn.id) ?? false;
}
function toggleProcess(turnId: string) {
  const next = !(processOverride.get(turnId) ?? false);
  processOverride.set(turnId, next);
  if (!next) return;
  const turn = chatTurns.value.find((item) => item.id === turnId);
  if (!turn || turn.role !== "agent") return;
  const seenIds = new Set<string>();
  for (const msg of turn.processMsgs) {
    if (!msg.data?.reasoning_omitted) continue;
    const messageId = String(msg.data?.source_message_id || msg.id || "");
    if (!messageId || seenIds.has(messageId)) continue;
    seenIds.add(messageId);
    emit("hydrate-details", msg);
  }
}

function runDurationLabel(turn: AgentChatTurn): string {
  if (turn.isLive) return "";
  const start = parseMessageTime(turn.startedAt);
  const end = parseMessageTime(turn.finishedAt);
  if (start == null || end == null || end < start) return "";
  return formatRunDuration(end - start);
}

function turnRunClock(turn: ChatTurn): string {
  if (turn.role !== "agent" || turn.isLive || !turn.finishedAt) return "";
  return formatRunClock(turn.finishedAt);
}

const processStepOverride = reactive(new Map<string, boolean>());
function isProcessStepOpen(msg: DisplayMessage): boolean {
  return processStepOverride.get(msg.id) ?? false;
}
function toggleProcessStep(msg: DisplayMessage) {
  const next = !isProcessStepOpen(msg);
  processStepOverride.set(msg.id, next);
  if (next) emit("hydrate-details", msg);
}

const emptyTurnThinking = computed(() => {
  if (props.hideProcess) return null;
  if (
    !props.querying ||
    waitingForAssistantChoice.value ||
    hasLiveAgentTurn.value ||
    !liveStreamingReasoning.value
  ) {
    return null;
  }
  return liveThinkingTrace([], liveStreamingReasoning.value, liveStreamingReasoningDone.value);
});

function activeHideProcessToolName(): string {
  const live = chatTurns.value.find(
    (turn): turn is AgentChatTurn => turn.role === "agent" && turn.isLive,
  );
  if (live) {
    for (let i = live.messages.length - 1; i >= 0; i -= 1) {
      const msg = live.messages[i];
      if (
        isPendingToolCall(msg) &&
        isUnresolvedToolCall(msg, resolvedCallIds.value) &&
        msg.tool_name &&
        !isSilentStatusTool(msg.tool_name)
      ) {
        return resolveDisplayToolName(msg);
      }
    }
  }
  if (liveQueryStatus.value?.phase === "tools" && liveQueryStatus.value.toolName) {
    const name = formatToolDisplayName(liveQueryStatus.value.toolName);
    if (name && !isSilentStatusTool(name)) return name;
  }
  return "";
}

const liveStatusHint = computed(() => {
  if (!props.querying || waitingForAssistantChoice.value) return "";
  if (continueRailTurnId.value) return "";
  if (props.hideProcess) {
    if (Boolean(props.pendingPermission) || Boolean(pendingFeedbackMessage.value)) return "";
    const streamingVisible = Boolean(
      liveInFlightStreamId.value &&
        props.messages.some(
          (msg) =>
            msg.id === liveInFlightStreamId.value &&
            renderKind(msg) === "agent" &&
            Boolean(assistantVisibleText(msg.display_content).trim()),
        ),
    );
    if (streamingVisible) return "";
    const activeTool = activeHideProcessToolName();
    if (activeTool) {
      return t("chat.assistant.doingAction", { action: toolNowLabel(activeTool) });
    }
    return t("chat.assistant.thinkingBubble");
  }
  if (liveInFlightStreamId.value) return "";
  const live = chatTurns.value.find(
    (turn): turn is AgentChatTurn => turn.role === "agent" && turn.isLive,
  );
  if (live) {
    const visibleLiveTools = live.messages.filter(
      (msg) => !isTodoWriteTrace(msg) && !isSubagentDelegationTrace(msg),
    );
    if (liveHasInProgressTool(visibleLiveTools)) return "";
  }
  if (liveStreamingReasoning.value && !liveStreamingReasoningDone.value) return "";
  const hasActiveSubagents = Boolean(
    live && (activeSubagentCards(live).length > 0 || promotedActiveSubagentCards(live).length > 0),
  );
  if (liveQueryStatus.value?.phase === "waiting_subagents") {
    return hasActiveSubagents ? "" : t("chat.thinking");
  }
  if (liveQueryStatus.value?.phase === "tools") {
    const toolName = liveQueryStatus.value.toolName.trim();
    if (!toolName || isSilentStatusTool(toolName)) return t("chat.thinking");
    if (isDelegationToolName(toolName)) {
      return hasActiveSubagents ? "" : t("chat.thinking");
    }
    return toolNowLabel(toolName);
  }
  return t("chat.thinking");
});

const isHeroEmpty = computed(
  () =>
    !props.historyLoading &&
    !props.messages.length &&
    !props.welcomeMessage &&
    !props.hideProcess &&
    props.composerEnabled &&
    !props.readonly &&
    !props.querying &&
    !(props.queueEnabled && props.queuedMessages?.length) &&
    !showComposerDock.value &&
    !liveStatusHint.value &&
    !emptyTurnThinking.value,
);

let activeComposerAnim: Animation | null = null;
let lastHeroSessionId = props.sessionId;

// FLIP glide when the composer transitions between centered hero-empty and bottom-docked.
// Must run in ChatPanel's flush:"pre" watcher so prevTop is measured before .chat--hero-empty patches.
watch(
  isHeroEmpty,
  (next, prev) => {
    const el = composerHostRef.value?.getFooterEl() ?? null;
    const sameSession = props.sessionId === lastHeroSessionId;
    lastHeroSessionId = props.sessionId;
    if (!el || next === prev) return;

    const shouldGlide =
      (!next && prev && sameSession && !props.historyLoading) ||
      (next && !prev && !props.historyLoading);
    if (!shouldGlide) return;

    const reduceMotion =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    if (reduceMotion || typeof el.animate !== "function") return;

    const prevTop = el.getBoundingClientRect().top;
    void nextTick(() => {
      const target = composerHostRef.value?.getFooterEl() ?? null;
      if (!target) return;
      const nextTop = target.getBoundingClientRect().top;
      const deltaY = prevTop - nextTop;
      if (Math.abs(deltaY) < 4) return;
      activeComposerAnim?.cancel();
      activeComposerAnim = target.animate(
        [{ transform: `translateY(${deltaY}px)` }, { transform: "translateY(0)" }],
        {
          duration: 460,
          easing: "cubic-bezier(0.22, 1, 0.36, 1)",
        },
      );
      activeComposerAnim.onfinish = () => {
        activeComposerAnim = null;
      };
      activeComposerAnim.oncancel = () => {
        activeComposerAnim = null;
      };
    });
  },
  { flush: "pre" },
);

let pendingSessionFollow = true;

watch(
  () => [props.sessionId, props.projectId] as const,
  ([_sessionId, _projectId], previous) => {
    if (previous === undefined) return;
    cancelOlderRestore();
    composerHostRef.value?.resetForSessionSwitch();
    pendingSessionFollow = true;
    if (!props.historyLoading) {
      pendingSessionFollow = false;
      scrollToBottom(true, { immediate: true });
    }
  },
  { flush: "post" },
);

watch(
  () => props.historyLoading,
  (loading) => {
    if (loading || !pendingSessionFollow) return;
    pendingSessionFollow = false;
    scrollToBottom(true, { immediate: true });
  },
  { flush: "post" },
);

watch(
  () => props.messages.length,
  () => {
    if (!props.historyLoadingOlder && !hasOlderScrollAnchor()) {
      scrollToBottom();
    }
  },
);

watch(
  () => {
    const streamId = liveInFlightStreamId.value;
    const streamingMsg = streamId
      ? props.messages.find((item) => item.id === streamId)
      : undefined;
    return [
      props.messages[props.messages.length - 1]?.display_content,
      streamingMsg?.display_content,
    ] as const;
  },
  () => {
    scrollToBottom();
  },
);

watch(turnOutcome, (outcome) => {
  if (!outcome) return;
  scrollToBottom();
});

watch(liveStreamingReasoning, () => {
  scrollToBottom();
});

watch(
  () =>
    Object.values(liveSubagentRuns.value)
      .map((run) => `${run.runId}:${run.status}:${run.progress}:${run.messages.length}`)
      .join("|"),
  (next, prev) => {
    if (next && next !== prev) scrollToBottom();
  },
);

watch(
  () => props.pendingPermission?.request_id,
  () => {
    if (props.pendingPermission) scrollToBottom(true);
  },
);

watch(
  () => pendingFeedbackMessage.value?.id,
  (id) => {
    if (id) scrollToBottom(true);
  },
);

function handleComposerSend(
  context: ComposerContext,
  attachments: WorkspaceAttachmentRef[],
  text?: string,
) {
  emit("send", context, attachments, text);
  scrollToBottom(true);
}

const editingUserId = ref("");
const editDraft = ref("");
const editSubmitting = ref(false);
const replaceConfirmChecking = ref(false);
const replaceConfirmOpen = ref(false);
const replaceConfirmHasActive = ref(false);
const editPreview = ref<ReplaceTurnPreviewData | null>(null);
const editConflictKind = ref<"" | "reconfirm" | "stale" | "preview_failed">("");
const replaceConfirmShowsActive = computed(
  () => replaceConfirmHasActive.value || Boolean(props.querying),
);
const editBusy = computed(() => editSubmitting.value || replaceConfirmChecking.value);
const canSubmitEdit = computed(() => Boolean(editDraft.value.trim()));
const editInputRef = ref<HTMLTextAreaElement | null>(null);
let editPreviewToken = 0;
const EDIT_MIN_HEIGHT = Math.round(15 * 1.625 * 2);
const EDIT_MAX_HEIGHT = 200;

function resizeEditField(event?: Event) {
  const fromEvent = event?.target instanceof HTMLTextAreaElement ? event.target : null;
  const el = fromEvent ?? editInputRef.value;
  if (!el) return;
  el.style.height = "auto";
  const contentHeight = el.scrollHeight;
  const next = Math.min(Math.max(contentHeight, EDIT_MIN_HEIGHT), EDIT_MAX_HEIGHT);
  el.style.height = `${next}px`;
  el.style.overflowY = contentHeight > EDIT_MAX_HEIGHT ? "auto" : "hidden";
}

function bindEditInput(el: Element | ComponentPublicInstance | null) {
  const next = el instanceof HTMLTextAreaElement ? el : null;
  const isNew = next !== null && next !== editInputRef.value;
  editInputRef.value = next;
  if (!isNew || replaceConfirmOpen.value) return;
  void nextTick(() => {
    resizeEditField();
    if (!replaceConfirmOpen.value) editInputRef.value?.focus();
  });
}

function startEdit(turn: { msg: { id: string; display_content?: string } }) {
  if (editBusy.value || reviewQuerying.value) return;
  editPreviewToken += 1;
  editingUserId.value = turn.msg.id;
  editDraft.value = turn.msg.display_content || "";
  editSubmitting.value = false;
  replaceConfirmChecking.value = false;
  replaceConfirmOpen.value = false;
  replaceConfirmHasActive.value = false;
  editPreview.value = null;
  editConflictKind.value = "";
}

function finishEdit() {
  editPreviewToken += 1;
  editSubmitting.value = false;
  replaceConfirmChecking.value = false;
  replaceConfirmOpen.value = false;
  replaceConfirmHasActive.value = false;
  editingUserId.value = "";
  editDraft.value = "";
  editPreview.value = null;
  editConflictKind.value = "";
}

function cancelEdit() {
  if (editSubmitting.value) return;
  finishEdit();
}

async function submitEdit() {
  if (
    !editingUserId.value ||
    editBusy.value ||
    replaceConfirmOpen.value ||
    editConflictKind.value === "stale" ||
    !canSubmitEdit.value
  ) {
    return;
  }
  const targetId = editingUserId.value;
  const targetSessionId = props.sessionId;
  const prevTargetId = editPreview.value?.target_message_id || "";
  if (props.previewReplaceTurn) {
    if (editConflictKind.value === "reconfirm" && editPreview.value) {
      replaceConfirmHasActive.value = Boolean(
        editPreview.value.has_active_tasks || props.querying,
      );
      replaceConfirmOpen.value = true;
      return;
    }
    const token = ++editPreviewToken;
    replaceConfirmChecking.value = true;
    let preview: ReplaceTurnPreviewData | null = null;
    try {
      preview = await props.previewReplaceTurn(targetId);
    } catch {
      preview = null;
    } finally {
      if (token === editPreviewToken) replaceConfirmChecking.value = false;
    }
    if (
      token !== editPreviewToken ||
      props.sessionId !== targetSessionId ||
      editingUserId.value !== targetId ||
      !isLatestUser(targetId)
    ) {
      return;
    }
    if (!preview) {
      // Fail closed: never open confirmation or bypass preview when version check fails.
      editPreview.value = null;
      editConflictKind.value = "preview_failed";
      return;
    }
    if (prevTargetId && preview.target_message_id !== prevTargetId) {
      editPreview.value = null;
      editConflictKind.value = "stale";
      return;
    }
    editPreview.value = preview;
    editConflictKind.value = "";
    replaceConfirmHasActive.value = Boolean(preview.has_active_tasks || props.querying);
  } else {
    replaceConfirmHasActive.value = Boolean(props.querying);
  }
  replaceConfirmOpen.value = true;
}

function cancelReplaceConfirm() {
  replaceConfirmOpen.value = false;
  void nextTick(() => {
    editInputRef.value?.focus();
  });
}

function confirmReplaceEdit() {
  if (
    !editingUserId.value ||
    editSubmitting.value ||
    editConflictKind.value === "stale" ||
    !canSubmitEdit.value
  ) {
    replaceConfirmOpen.value = false;
    return;
  }
  if (!isLatestUser(editingUserId.value)) {
    finishEdit();
    return;
  }
  const preview = editPreview.value;
  if (props.previewReplaceTurn && !preview) {
    replaceConfirmOpen.value = false;
    editConflictKind.value = "preview_failed";
    return;
  }
  replaceConfirmOpen.value = false;
  editSubmitting.value = true;
  editConflictKind.value = "";
  const targetId = preview?.target_message_id || editingUserId.value;
  emit("replace-turn", targetId, editDraft.value, preview);
}

function isLatestUser(id: string) {
  for (let index = chatTurns.value.length - 1; index >= 0; index -= 1) {
    const turn = chatTurns.value[index];
    if (turn.role === "user") return turn.msg.id === id;
  }
  return false;
}

function onEditKeydown(event: KeyboardEvent) {
  if (replaceConfirmOpen.value) {
    if (event.key === "Escape") {
      event.preventDefault();
      cancelReplaceConfirm();
      return;
    }
    event.preventDefault();
    return;
  }
  if (editBusy.value) {
    event.preventDefault();
    return;
  }
  if (event.key === "Escape") {
    event.preventDefault();
    cancelEdit();
    return;
  }
  if (event.key === "Enter" && !event.shiftKey) {
    if (event.isComposing) return;
    event.preventDefault();
    void submitEdit();
  }
}

watch(
  () => props.sessionId,
  () => {
    if (editingUserId.value) finishEdit();
  },
);

watch(
  () => props.messages.map((item) => item.id).join("\n"),
  () => {
    if (!editingUserId.value) return;
    if (!isLatestUser(editingUserId.value)) {
      finishEdit();
    }
  },
);

watch(
  () => chatStore.replaceFailTick,
  () => {
    if (editSubmitting.value) editSubmitting.value = false;
    if (!editingUserId.value || chatStore.replaceFailCode !== "source_changed") return;
    const prevTargetId = editPreview.value?.target_message_id || editingUserId.value;
    const targetSessionId = props.sessionId;
    const token = ++editPreviewToken;
    replaceConfirmOpen.value = false;
    if (!props.previewReplaceTurn) {
      editConflictKind.value = "stale";
      return;
    }
    replaceConfirmChecking.value = true;
    void props
      .previewReplaceTurn(prevTargetId)
      .then((refreshed) => {
        if (
          token !== editPreviewToken ||
          props.sessionId !== targetSessionId ||
          !editingUserId.value
        ) {
          return;
        }
        if (refreshed && refreshed.target_message_id === prevTargetId) {
          editPreview.value = refreshed;
          replaceConfirmHasActive.value = Boolean(refreshed.has_active_tasks || props.querying);
          editConflictKind.value = "reconfirm";
          return;
        }
        editPreview.value = null;
        editConflictKind.value = "stale";
      })
      .catch(() => {
        if (
          token === editPreviewToken &&
          props.sessionId === targetSessionId &&
          editingUserId.value
        ) {
          editPreview.value = null;
          editConflictKind.value = "preview_failed";
        }
      })
      .finally(() => {
        if (token === editPreviewToken) replaceConfirmChecking.value = false;
      });
  },
);

onMounted(() => {
  if (!props.readonly) void loadAgentNames();
  if (!props.historyLoading && pendingSessionFollow) {
    pendingSessionFollow = false;
    if (props.messages.length > 0) {
      scrollToBottom(true, { immediate: true });
    }
  }
  void nextTick(() => {
    setupScrollSpy();
  });
});

onUnmounted(() => {
  activeComposerAnim?.cancel();
  activeComposerAnim = null;
  for (const timer of copiedTimers.values()) window.clearTimeout(timer);
  copiedTimers.clear();
  copiedIds.clear();
});

defineExpose({
  scrollToBottom,
  scrollToMessage,
});
</script>

<style scoped src="./chat/chatPanel.css"></style>
