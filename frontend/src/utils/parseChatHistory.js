/**
 * 解析后端聊天历史为前端消息结构，并按 maxBytes 从前截断。
 * @param {Object|Array} data - 后端历史数据（{chats:[...]} 或消息数组）
 * @param {string[]} [completedToolIds=[]] - 已完成的 tool_call id 列表
 * @returns {Array} 消息数组（含 contentBlocks）
 */
/** 从前面移除旧消息，保留总内容 ≤ maxBytes 的最新消息 */
function _truncateHistory(messages, maxBytes) {
  if (messages.length === 0) return messages
  let totalBytes = 0
  for (const m of messages) {
    totalBytes += (m.content || '').length * 2  // UTF-16 近似字节数
    if (m.contentBlocks) {
      for (const b of m.contentBlocks) {
        totalBytes += (b.content || '').length * 2
        totalBytes += (b.args || '').length * 2
        totalBytes += (b.result || '').length * 2
      }
    }
  }
  if (totalBytes <= maxBytes) return messages
  // 从前面开始移除，直到总大小 ≤ maxBytes
  let removed = 0
  while (removed < messages.length && totalBytes > maxBytes) {
    const m = messages[removed]
    let msgBytes = (m.content || '').length * 2
    if (m.contentBlocks) {
      for (const b of m.contentBlocks) {
        msgBytes += (b.content || '').length * 2
        msgBytes += (b.args || '').length * 2
        msgBytes += (b.result || '').length * 2
      }
    }
    totalBytes -= msgBytes
    removed++
  }
  if (removed > 0) {
    messages.splice(0, removed)
    const skipped = removed
    messages.unshift({
      role: 'system',
      content: `（已省略 ${skipped} 条早期消息，共 ${(totalBytes / 1024).toFixed(0)}KB）`,
      time: new Date().toISOString(),
      contentBlocks: []
    })
  }
  return messages
}

/**
 * 解析后端聊天历史为前端消息结构（含思维链/工具调用块重建与超大历史截断）
 * @param {Object|Array} data - 后端历史：{chats:[...]} 或消息数组
 * @param {string[]} completedToolIds - 已完成工具调用 id 列表
 * @returns {Array} 前端消息数组（带 contentBlocks）
 */
function parseChatHistory(data, completedToolIds = []) {
  const MAX_DISPLAY_BYTES = 200 * 1024  // 200KB 显示上限
  const messages = []
  if (Array.isArray(data.chats)) {
    const msgs = []
    for (const row of data.chats) {
      if (row.role === 'user' || row.role === 'assistant') {
        const content = Array.isArray(row.content)
          ? row.content.find(c => c.type === 'text')?.text || ''
          : row.content
        msgs.push({ role: row.role, content, time: row.time || new Date().toISOString(), contentBlocks: [] })
      }
    }
    return _truncateHistory(msgs, MAX_DISPLAY_BYTES)
  }
  if (Array.isArray(data)) {
    for (const row of data) {
      if (row.role === 'tool' && row.tool_call_id && row.content) {
        const resultText = Array.isArray(row.content)
          ? (row.content.find(c => c.type === 'text')?.text || '')
          : (typeof row.content === 'string' ? row.content : JSON.stringify(row.content))
        // 从最近的 assistant 消息向前搜索匹配的 tool_call 块
        for (let mi = messages.length - 1; mi >= 0; mi--) {
          const msg = messages[mi]
          if (msg.role !== 'assistant' || !msg.contentBlocks) continue
          const tc = msg.contentBlocks.find(
            b => b.type === 'tool_call' && b.id === row.tool_call_id && b.status !== 'completed'
          )
          if (tc) {
            tc.result = resultText
            tc.status = 'completed'
            break
          }
        }
        continue
      }
      if (row.role === 'user' || row.role === 'assistant') {
        if (row.role === 'tool') continue
        const content = Array.isArray(row.content)
          ? (row.content.find(c => c.type === 'text')?.text || '')
          : row.content

        // 提取思维链（reasoning_content），与流式结构 {type:'think',content,collapsed} 保持一致
        let thinkText = ''
        if (row.role === 'assistant' && row.reasoning_content) {
          thinkText = typeof row.reasoning_content === 'string'
            ? row.reasoning_content
            : (Array.isArray(row.reasoning_content)
              ? row.reasoning_content.map(p => (p && p.type === 'text' ? (p.text || '') : '')).join('')
              : String(row.reasoning_content || ''))
        }

        // 重建 tool_call 块（assistant 带 tool_calls 时）
        if (row.role === 'assistant' && Array.isArray(row.tool_calls) && row.tool_calls.length > 0) {
          const blocks = []
          if (thinkText) blocks.push({ type: 'think', content: thinkText, collapsed: true })
          if (content) blocks.push({ type: 'message', content })
          for (const tc of row.tool_calls) {
            blocks.push({
              type: 'tool_call',
              tool: tc.function?.name || '',
              args: tc.function?.arguments || '',
              id: tc.id || '',
              status: completedToolIds.includes(tc.id) ? 'completed' : 'calling',
              collapsed: true,
            })
          }
          messages.push({ role: 'assistant', content: content || '', time: row.time || '', contentBlocks: blocks })
          continue
        }

        if (row.role === 'assistant' && (content || thinkText)) {
          const blocks = []
          if (thinkText) blocks.push({ type: 'think', content: thinkText, collapsed: true })
          if (content) blocks.push({ type: 'message', content })
          messages.push({ role: 'assistant', content, time: row.time || '', contentBlocks: blocks })
        } else {
          messages.push({ role: row.role, content, time: row.time || new Date().toISOString(), contentBlocks: [] })
        }
      }
    }
  }
  return _truncateHistory(messages, MAX_DISPLAY_BYTES)
}

export { parseChatHistory, _truncateHistory }
