import { nextTick, ref } from 'vue'

function createMessageQueue(deps) {
  const {
    currentConversationId,
    currentMessages,
    conversations,
    inputMessage,
    isSending,
    sendMessage,
  } = deps

  // 发送中再输入的消息进入队列，显示在输入框上方；可单条取消/清空；
  // 持久化到 localStorage，刷新不丢失；当前回复完成后自动按序发送。
  const messageQueue = ref([])
  const QUEUE_KEY = 'ai_message_queue'
  const queueStarting = ref(false)

  function saveQueue() {
    try {
      localStorage.setItem(QUEUE_KEY, JSON.stringify(messageQueue.value))
    } catch {}
  }

  function restoreQueue() {
    try {
      const raw = localStorage.getItem(QUEUE_KEY)
      if (raw) {
        const arr = JSON.parse(raw)
        if (Array.isArray(arr)) messageQueue.value = arr.filter(q => q && q.id && typeof q.text === 'string')
      }
    } catch {}
  }

  function enqueueMessage(text) {
    const t = String(text || '').trim()
    if (!t) return
    messageQueue.value.push({
      id: Date.now().toString() + Math.random().toString(36).slice(2, 6),
      sessionId: currentConversationId.value || '',
      text: t,
      time: new Date().toISOString(),
    })
    saveQueue()
  }

  function removeFromQueue(id) {
    messageQueue.value = messageQueue.value.filter(q => q.id !== id)
    saveQueue()
  }

  function clearQueue() {
    messageQueue.value = []
    saveQueue()
  }

  // 出队：仅当空闲且队首存在属于当前会话的待发消息时自动发送
  // 初始恢复是否完成（会话/运行中任务状态确认后）才允许自动出队，避免刷新瞬间与恢复逻辑竞态
  let initialRestoreDone = false
  let queueRetryCount = 0

  function markInitialRestoreDone() {
    initialRestoreDone = true
  }

  function processQueue() {
    if (!initialRestoreDone || isSending.value || queueStarting.value) return
    const sid = currentConversationId.value
    const qIdx = messageQueue.value.findIndex(q => q.sessionId === sid)
    if (qIdx === -1) return
    const item = messageQueue.value.splice(qIdx, 1)[0]
    saveQueue()
    nextTick(() => {
      inputMessage.value = item.text
      sendMessage(item.text, qIdx)
    })
  }

  // 启动被拒（如“已有任务”）时把消息放回队列原位置并延时重试；超过上限则提示放弃
  function requeueFailedStart(text, queueIndex, reason) {
    queueRetryCount++
    const item = {
      id: Date.now().toString() + Math.random().toString(36).slice(2, 6),
      sessionId: currentConversationId.value || '',
      text,
      time: new Date().toISOString(),
      _retry: queueRetryCount,
    }
    const at = typeof queueIndex === 'number' && queueIndex >= 0
      ? Math.min(queueIndex, messageQueue.value.length)
      : messageQueue.value.length
    messageQueue.value.splice(at, 0, item)
    saveQueue()
    console.warn(`[队列] 发送被拒（${reason}），已放回队列，2.5s 后重试（第 ${queueRetryCount} 次）`)
    setTimeout(processQueue, 2500)
  }

  function sessionLabel(sessionId) {
    const c = conversations.value.find(c => c.id === sessionId)
    if (c && c.title) return c.title.slice(0, 12)
    if (sessionId === currentConversationId.value && currentMessages.value.length) {
      const firstUser = currentMessages.value.find(m => m.role === 'user')
      if (firstUser) {
        const c0 = Array.isArray(firstUser.content) ? (firstUser.content.find(i => i.type === 'text')?.text || '') : firstUser.content
        if (typeof c0 === 'string' && c0) return c0.slice(0, 12)
      }
    }
    return sessionId ? String(sessionId).slice(0, 8) : '新对话'
  }

  function resetQueueRetryCount() {
    queueRetryCount = 0
  }

  return {
    messageQueue,
    queueStarting,
    saveQueue,
    restoreQueue,
    enqueueMessage,
    sessionLabel,
    removeFromQueue,
    clearQueue,
    markInitialRestoreDone,
    processQueue,
    requeueFailedStart,
    resetQueueRetryCount,
  }
}

export { createMessageQueue }
