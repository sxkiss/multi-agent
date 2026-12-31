import { nextTick } from 'vue'
import { parseChatHistory } from '../utils/parseChatHistory.js'
import { buildExportFilename } from '../utils/export.js'

function createConversations(deps) {
  const {
    conversations,
    currentConversationId,
    currentMessages,
    streamingContentBlocks,
    isSending,
    inputMessage,
    chatMode,
    ocWorkspace,
    groupWorkspace,
    chatMainRef,
    apiGet,
    apiPost,
    abortCurrentRequest,
    clearThinkingTimer,
    markInitialRestoreDone,
    processQueue,
    resumeRunningJobIfAny,
  } = deps

  const resetConversation = () => {
    currentConversationId.value = null
    currentMessages.value = []
    streamingContentBlocks.value = []
  }

  // saveConversation - updates local list only
  function saveConversation() {
    if (!currentConversationId.value || currentMessages.value.length === 0) return
    const firstUserMsg = currentMessages.value.find(m => m.role === 'user')
    let title = '新对话'
    if (firstUserMsg) {
      if (typeof firstUserMsg.content === 'string') {
        title = firstUserMsg.content.substring(0, 30)
      } else if (Array.isArray(firstUserMsg.content)) {
        const textItem = firstUserMsg.content.find(item => item.type === 'text')
        title = textItem ? (textItem.text ? textItem.text.substring(0, 30) : '[图片消息]') : '[图片消息]'
      }
    }
    // 收集所有已完成（status=completed）的工具调用 ID，用于历史回放时恢复完成状态
    const completedToolIds = []
    for (const msg of currentMessages.value) {
      if (msg.contentBlocks) {
        for (const b of msg.contentBlocks) {
          if (b.type === 'tool_call' && b.status === 'completed') {
            completedToolIds.push(b.id)
          }
        }
      }
    }
    const convo = {
      id: currentConversationId.value,
      title,
      messages: currentMessages.value,
      completedToolIds: [...new Set(completedToolIds)],
      updatedAt: new Date().toISOString()
    }
    const existingIndex = conversations.value.findIndex(c => c.id === currentConversationId.value)
    if (existingIndex >= 0) {
      conversations.value[existingIndex] = convo
    } else {
      // 追加到末尾（新会话在底部），保持时间正序
      conversations.value.push(convo)
    }
  }

  function loadConversations() {
    const mode = chatMode.value || 'group'
    // 各模式只查自己的历史
    // group → 查 native（crew + single is_group）
    // single → 查 native source=single（只看非 is_group 的）
    // opencode/claude/codex → 查对应 source
    const params = new URLSearchParams()
    // mode 参数（后端严格按 mode 过滤，group 不会拉到 opencode/claude/codex）
    params.set('mode', mode)
    // workspace 过滤
    const isCliMode = ['opencode', 'claude', 'codex', 'dsh', 'single'].includes(mode)
    const ws = (isCliMode && ocWorkspace.value.trim()) ? ocWorkspace.value.trim()
      : (mode === 'group' && groupWorkspace.value.trim()) ? groupWorkspace.value.trim() : ''
    if (ws) params.set('workspace', ws)
    const url = '/api/chat/history' + (params.toString() ? '?' + params.toString() : '')
    apiGet(url, (result) => {
      if (result.status && result.data) {
        conversations.value = result.data.map(e => {
          // 从本地已缓存的消息中恢复工具完成状态，避免刷新后显示"未完成"
          const existing = conversations.value.find(c => c.id === e.session_id)
          const completedToolIds = (existing?.completedToolIds || [])
          return {
            id: e.session_id,
            title: Array.isArray(e.title)
              ? (e.title.find(t => t.type === 'text')?.text || '图片信息')
              : e.title,
            messages: [],
            workspace: e.workspace || '',
            source: e.source || '',
            is_group: !!e.is_group,
            completedToolIds,
            updatedAt: e.updated_at || '',
            timeStr: e.time_str || '',
            timestamp: Number(e.timestamp || 0),
          }
        })
      }
    })
  }

  // loadConversation 请求序号，防止快速切换会话时旧响应覆盖新会话
  let loadConversationSeq = 0

  function loadConversation(id) {
    // 仅本地断开旧订阅（后端任务不受影响）
    if (isSending.value) {
      abortCurrentRequest()
      clearThinkingTimer()
      isSending.value = false
    }
    streamingContentBlocks.value = []

    const seq = ++loadConversationSeq
    const idx = conversations.value.findIndex(c => c.id === id)
    const convo = idx >= 0 ? conversations.value[idx] : null
    // opencode / claude / codex / single 会话：回填到对应模式的 workspace 输入框
    if (convo) {
      if (convo.workspace) {
        const m = chatMode.value || 'group'
        if (['opencode', 'claude', 'codex', 'dsh', 'single'].includes(m)) {
          ocWorkspace.value = convo.workspace
        } else if (m === 'group') {
          groupWorkspace.value = convo.workspace
        }
      }
      // 注意：不根据会话 source 自动切换 chatMode —— 模式完全由顶部按钮控制，
      // 避免点开历史会话时被强制切回 opencode/claude/codex/single，导致集团模式失灵。
      const src = convo.source || ''
      // 若 workspace 已回填或会话源为 opencode/claude/codex/single，按当前模式+目录重查历史
      const curWs = (['opencode', 'claude', 'codex', 'dsh', 'single'].includes(chatMode.value) ? ocWorkspace.value : groupWorkspace.value).trim()
      if (curWs || (['opencode', 'claude', 'codex', 'dsh', 'single'].includes(src))) {
        loadConversations()
      }
    }
    if (idx >= 0 && conversations.value[idx].messages.length > 0) {
      currentConversationId.value = id
      currentMessages.value = [...conversations.value[idx].messages]
      localStorage.setItem('ai_last_conversation_id', String(id))
      markInitialRestoreDone()
      resumeRunningJobIfAny(id, seq)
      processQueue()
      nextTick(() => { if (chatMainRef.value?.forceScrollToBottom) chatMainRef.value.forceScrollToBottom() })
      return
    }

    apiGet('/api/chat/messages?session_id=' + encodeURIComponent(id) + '&source=' + encodeURIComponent(convo?.source || ''), (result) => {
      // 竞态保护：只应用最新一次请求的结果
      if (seq !== loadConversationSeq) return
      if (result.status && result.data) {
        currentConversationId.value = id
        const convoData = conversations.value.find(c => c.id === id)
        currentMessages.value = parseChatHistory(result.data, convoData?.completedToolIds || [])
        localStorage.setItem('ai_last_conversation_id', String(id))
        markInitialRestoreDone()
        resumeRunningJobIfAny(id, seq)
        processQueue()
        nextTick(() => { if (chatMainRef.value?.forceScrollToBottom) chatMainRef.value.forceScrollToBottom() })
      } else {
        markInitialRestoreDone()
        console.warn('加载会话历史失败:', result && result.msg)
        const tip = window.layer?.msg
        if (tip) tip(result?.msg || '加载会话历史失败', { icon: 2 })
      }
    })
  }

  function deleteConversation(id) {
    if (!id) return
    if (!window.confirm('确定要删除这个对话吗?')) return
    apiPost('/api/chat/delete', { session_id: id }, (result) => {
      if (result.status) {
        conversations.value = conversations.value.filter(c => c.id !== id)
        if (currentConversationId.value === id) {
          resetConversation()
          localStorage.removeItem('ai_last_conversation_id')
        }
      } else if (window.layer) {
        window.layer.msg(result.msg || '删除失败', { icon: 2 })
      }
    })
  }

  function deleteConversations(ids) {
    if (!Array.isArray(ids) || ids.length === 0) return
    if (!window.confirm(`确定要删除选中的 ${ids.length} 个对话吗?`)) return
    apiPost('/api/chat/delete_batch', { session_ids: ids }, (result) => {
      if (result.status) {
        const removed = new Set(ids)
        conversations.value = conversations.value.filter(c => !removed.has(c.id))
        if (removed.has(currentConversationId.value)) {
          resetConversation()
          localStorage.removeItem('ai_last_conversation_id')
        }
        loadConversations()
        } else if (window.layer) {
          window.layer.msg(result.msg || '批量删除失败', { icon: 2 })
        }
    })
  }

  // 导出会话（P4）：拉取 Markdown 内容并触发浏览器下载
  function exportConversation(id) {
    if (!id) return
    apiGet(`/api/session/export?session_id=${encodeURIComponent(id)}&format=markdown`, (result) => {
      if (result.status && result.data) {
        const content = result.data.content || ''
        const blob = new Blob([content], { type: 'text/markdown;charset=utf-8' })
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        const safeName = buildExportFilename(id)
        a.href = url
        a.download = `conversation_${safeName}.md`
        document.body.appendChild(a)
        a.click()
        document.body.removeChild(a)
        setTimeout(() => URL.revokeObjectURL(url), 2000)
        if (window.layer) window.layer.msg('已导出为 Markdown', { icon: 1 })
      } else if (window.layer) {
        window.layer.msg((result && result.msg) || '导出失败', { icon: 2 })
      }
    })
  }

  function createNewConversation() {
    // 仅本地断开订阅（后端任务不受影响）
    if (isSending.value) {
      abortCurrentRequest()
      clearThinkingTimer()
      isSending.value = false
    }
    resetConversation()
    inputMessage.value = ''
    streamingContentBlocks.value = []
    localStorage.removeItem('ai_last_conversation_id')
  }

  return {
    conversations,
    currentConversationId,
    resetConversation,
    saveConversation,
    loadConversations,
    loadConversation,
    deleteConversation,
    deleteConversations,
    exportConversation,
    createNewConversation,
  }
}

export { createConversations }
