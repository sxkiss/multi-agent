import { ref } from 'vue'

function createStreamingHandlers(deps) {
  const {
    currentConversationId,
    currentMessages,
    streamingContentBlocks,
    streamingThinkCollapsed,
    isSending,
    chatMode,
    saveConversation,
    updateQuota,
    processQueue,
    scrollToBottom,
  } = deps

  const isTyping = ref(false)
  let thinkingTimer = null

  // 思考状态：3 秒无首包后显示提示，收到数据或结束时关闭
  function resetThinkingTimer() {
    isTyping.value = false
    if (thinkingTimer) {
      clearTimeout(thinkingTimer)
      thinkingTimer = null
    }
    thinkingTimer = setTimeout(() => {
      if (isSending.value) {
        isTyping.value = true
      }
    }, 3000)
  }

  function clearThinkingTimer() {
    if (thinkingTimer) {
      clearTimeout(thinkingTimer)
      thinkingTimer = null
    }
    isTyping.value = false
  }

  // 发送 / 重新生成 / 断线重连续播 共用同一套事件处理逻辑
  function buildStreamHandlers(sessionId) {
    // 会话隔离：只有当前查看的会话仍是本任务时才操作 UI 状态。
    // 注意：CLI 模式（claude/opencode/codex）的 meta_info 会把 currentConversationId
    // 从前端临时 id 改写为 CLI 真实会话 id，必须用可变的 activeSessionId 跟随改写，
    // 否则改写后 isMine 恒为 false，后续 message/message_think/message_end 全被挡掉 →
    // 前端看不到实时输出（group/single 不改 id 故不受影响）。
    let activeSessionId = sessionId
    const isMine = () => activeSessionId === currentConversationId.value
    return {
      onChunk: (chunk) => {
        if (!isMine()) return
        resetThinkingTimer()
        const blocks = streamingContentBlocks.value
        // If thinking block exists, set collapsed flag
        if (blocks.some(b => b.type === 'think')) {
          streamingThinkCollapsed.value = true
        }
        const lastBlock = blocks[blocks.length - 1]
        if (lastBlock && lastBlock.type === 'message') {
          lastBlock.content += chunk
        } else {
          blocks.push({ type: 'message', content: chunk })
        }
        scrollToBottom()
      },
      onComplete: () => {
        if (!isMine()) return
        clearThinkingTimer()
        const blocks = streamingContentBlocks.value
        // Collapse thinking blocks
        blocks.forEach(b => {
          if (b.type === 'think') b.collapsed = true
        })
        streamingThinkCollapsed.value = true

        // Push assistant message with the blocks
        currentMessages.value.push({
          role: 'assistant',
          content: blocks.filter(b => b.type === 'message').map(b => b.content).join(''),
          time: new Date().toISOString(),
          contentBlocks: [...blocks]
        })
        streamingContentBlocks.value = []
        isSending.value = false
        saveConversation()
        updateQuota()
        processQueue()
      },
      onError: (error) => {
        if (!isMine()) return
        clearThinkingTimer()
        const blocks = streamingContentBlocks.value
        blocks.push({ type: 'message', content: error })
        currentMessages.value.push({
          role: 'assistant',
          content: error,
          time: new Date().toISOString(),
          contentBlocks: [...blocks]
        })
        streamingContentBlocks.value = []
        isSending.value = false
        saveConversation()
        updateQuota()
        processQueue()
      },
      onThink: (thinkContent) => {
        if (!isMine()) return
        resetThinkingTimer()
        const blocks = streamingContentBlocks.value
        const lastBlock = blocks[blocks.length - 1]
        if (lastBlock && lastBlock.type === 'think') {
          lastBlock.content += thinkContent
        } else {
          // Collapse previous think if exists
          blocks.forEach(b => {
            if (b.type === 'think') b.collapsed = true
          })
          blocks.push({ type: 'think', content: thinkContent, collapsed: false })
        }
        streamingThinkCollapsed.value = false
        scrollToBottom()
      },
      onToolCall: (toolData) => {
        if (!isMine()) return
        resetThinkingTimer()
        const blocks = streamingContentBlocks.value
        // 兼容后端字段：chunk 用 "tool"（部分实现用 "name"）
        const { id, args } = toolData
        const toolName = toolData.name || toolData.tool || ''
        let parsedArgs = ''
        try {
          const parsed = JSON.parse(args)
          parsedArgs = typeof parsed === 'string' ? parsed : JSON.stringify(parsed, null, 2)
        } catch {
          parsedArgs = args || ''
        }

        // TodoWrite special handling
        let todoItems = null
        try {
          const parsed = JSON.parse(args)
          if (parsed.todos && Array.isArray(parsed.todos)) {
            todoItems = parsed.todos
          }
        } catch {}

        // 替换语义：后端会先发占位事件(args="")，执行前再发完整参数事件。
        // 已存在同 id 块时用新参数整体替换，避免旧版"追加拼接"造成的 args 损坏。
        if (todoItems) {
          const existingIdx = blocks.findIndex(b => b.type === 'tool_call' && b.todoItems)
          if (existingIdx >= 0) {
            if (args) {
              blocks[existingIdx].args = args
              blocks[existingIdx].todoItems = todoItems
            }
            blocks[existingIdx].description = parsedArgs
            blocks[existingIdx].status = 'calling'
          } else {
            blocks.push({
              type: 'tool_call',
              tool: toolName,
              args: parsedArgs,
              id: id,
              status: 'calling',
              collapsed: true,
              description: parsedArgs,
              todoItems
            })
          }
        } else {
          const existingIdx = blocks.findIndex(b => b.type === 'tool_call' && b.id === id)
          if (existingIdx >= 0) {
            if (args && args.trim()) blocks[existingIdx].args = args
            blocks[existingIdx].status = 'calling'
          } else {
            blocks.push({
              type: 'tool_call',
              tool: toolName,
              args: parsedArgs,
              id: id,
              status: 'calling',
              collapsed: true
            })
          }
        }
        scrollToBottom()
      },
      onToolResult: (resultData) => {
        if (!isMine()) return
        const blocks = streamingContentBlocks.value
        const { id, result } = resultData
        const blockIdx = blocks.findIndex(b => b.type === 'tool_call' && b.id === id)
        if (blockIdx >= 0) {
          const block = blocks[blockIdx]
          block.result = result
          block.status = 'completed'
          // 保持折叠状态，不自动展开详情（默认折叠，点击 header 展开）
        }
      },
      onMetaInfo: (meta) => {
        if (!isMine()) return
        window.__temp_ai_msg_id = meta.ai_msg_id
        window.__temp_ai_msg_id_regen = meta.user_msg_id
        // The assistant message is pushed on completion; store the id for later use
        const lastMsg = currentMessages.value[currentMessages.value.length - 1]
        if (lastMsg && lastMsg.role === 'assistant') {
          lastMsg.id = meta.user_msg_id
        }
        // ── claude 模式续聊修复 ──
        // claude CLI 每次新建进程，真实会话 UUID 由后端生成并通过 meta_info 回传。
        // 必须把它写回 currentConversationId，否则下一轮 sendMessage 仍用旧的
        // Date.now() 字符串（非 UUID），后端判定 reuse_sid 为空 → 新建会话 → 上下文丢失。
        if (chatMode.value === 'claude' && meta.claude_session_id) {
          currentConversationId.value = meta.claude_session_id
          activeSessionId = meta.claude_session_id
          localStorage.setItem('ai_last_conversation_id', String(meta.claude_session_id))
        }
        // ── opencode 模式续聊修复 ──
        // opencode serve 生成真实 ses_ 前缀的会话 ID，通过 meta_info 回传。
        // 前端更新 currentConversationId，后续对话才能复用同一 opencode 会话。
        if (chatMode.value === 'opencode' && meta.opencode_session_id) {
          currentConversationId.value = meta.opencode_session_id
          activeSessionId = meta.opencode_session_id
          localStorage.setItem('ai_last_conversation_id', String(meta.opencode_session_id))
        }
        // ── codex 模式续聊修复 ──
        // codex exec 生成真实 thread_id，通过 meta_info 回传。
        // 前端更新 currentConversationId，后续对话才能复用同一 codex 会话。
        if (chatMode.value === 'codex' && meta.codex_thread_id) {
          currentConversationId.value = meta.codex_thread_id
          activeSessionId = meta.codex_thread_id
          localStorage.setItem('ai_last_conversation_id', String(meta.codex_thread_id))
        }
        // dsh headless 经 meta_info 回传真实 sessionId
        if (chatMode.value === 'dsh' && meta.dsh_session_id) {
          currentConversationId.value = meta.dsh_session_id
          activeSessionId = meta.dsh_session_id
          localStorage.setItem('ai_last_conversation_id', String(meta.dsh_session_id))
        }
      },
      onCompactSummary: (data) => {
        if (!isMine()) return
        // 剥离 XML/Markdown 代码块包装，保留纯文本
        let plain = (data.content || '').trim()
        plain = plain.replace(/```[a-z]*\n?/g, '').replace(/```\n?/g, '').replace(/^<summary>\s*/i, '').replace(/\s*<\/summary>$/i, '')
        // 展示「历史已压缩」提示卡（纯文本，不渲染 Markdown）
        const noticeText = `历史已压缩（合并后的最新摘要，上下文已折叠）：${plain.slice(0, 260)}${plain.length > 260 ? '…' : ''}`
        currentMessages.value.push({
          id: data.msg_id || `cs_${Date.now()}`,
          role: 'assistant',
          content: noticeText,
          time: data.timestamp ? new Date(data.timestamp * 1000).toISOString() : new Date().toISOString(),
          contentBlocks: [{ type: 'compact_summary', content: noticeText }]
        })
        scrollToBottom()
      },
    }
  }

  return {
    isTyping,
    resetThinkingTimer,
    clearThinkingTimer,
    buildStreamHandlers,
  }
}

export { createStreamingHandlers }
