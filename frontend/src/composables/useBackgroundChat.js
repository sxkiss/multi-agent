// 后台任务式对话：发送消息后由后端线程执行，前端通过 SSE 订阅事件流；
// 支持断点续传、意外断开重连，以及本地主动断开（后端任务继续运行）。

function createBackgroundChat(deps) {
  const {
    authOpts,
    chatMode,
    currentMessages,
    globalConfig,
    groupWorkspace,
    isMineFor,
    memberStatus,
    ocInstructions,
    ocTemplate,
    ocWorkspace,
    queueStarting,
    requeueFailedStart,
    resetQueueRetryCount,
    resetThinkingTimer,
    saveConversation,
    streamingContentBlocks,
    streamingThinkCollapsed,
    unescapeSSEString,
  } = deps

  let currentStreamController = null
  let eventSourceInstance = null
  let lastSeenEventId = -1

  // reasoning 退化重试：丢弃当前 attempt 已流出的块，保留此前已完成的工具调用。
  // 服务端随后会用新请求重新输出，任务不中断。
  function applyStreamReset() {
    const blocks = streamingContentBlocks.value
    let keep = blocks.length
    while (keep > 0) {
      const b = blocks[keep - 1]
      if (b.type === 'tool_call' && b.status === 'completed') break
      keep--
    }
    blocks.splice(keep)
    streamingThinkCollapsed.value = false
    resetThinkingTimer()
  }

  // 通用 SSE 行处理器：缓冲跨 chunk 残余行；捕获 id:（断点续传）/ event: / data:
  function createSSEProcessor(sessionId, handlers) {
    let buffer = ''
    let currentEventType = null
    let lastEventId = -1
    let completed = false
    // 追踪当前事件是否处于未完整状态（如只有 id: 或 event: 行，等待后续 data:）
    let pendingEvent = null

    const safeComplete = () => {
      if (completed) return
      completed = true
      handlers.onComplete?.()
    }

    const processLine = (rawLine) => {
      const line = rawLine.replace(/\r$/, '')
      if (!line) {
        // 空行表示事件结束：先处理累积的 pending 事件数据，再重置
        if (pendingEvent && pendingEvent.dataLines.length > 0) {
          const ev = pendingEvent.event || currentEventType || 'message'
          const eventData = pendingEvent.dataLines.join('\n')
          switch (ev) {
            case 'message_think':
              handlers.onThink?.(unescapeSSEString(eventData))
              break
            case 'message':
              handlers.onChunk?.(unescapeSSEString(eventData))
              break
            case 'stream_reset':
              applyStreamReset()
              break
            case 'tool_call':
              try {
                const tcData = JSON.parse(eventData)
                handlers.onToolCall?.(tcData)
                if (tcData.tool === 'Task' && tcData.args) {
                  try {
                    const args = typeof tcData.args === 'string' ? JSON.parse(tcData.args) : tcData.args
                    if (args.subagent_type) {
                      memberStatus.value = { ...memberStatus.value,
                        [args.subagent_type]: { status: 'running', dept: '', task: String(args.description||'').slice(0,60), ts: Date.now() }
                      }
                    }
                  } catch {}
                }
              } catch (e) { console.error('parse tool_call:', e) }
              break
            case 'tool_result':
              try { handlers.onToolResult?.(JSON.parse(eventData)) } catch (e) { console.error('parse tool_result:', e) }
              break
            case 'meta_info':
              try { handlers.onMetaInfo?.(JSON.parse(eventData)) } catch (e) { console.error('parse meta_info:', e) }
              break
            case 'usage':
              break
            case 'crew_step':
              try {
                const d = JSON.parse(eventData)
                memberStatus.value = {
                  ...memberStatus.value,
                  [d.agent]: { status: d.status, dept: d.dept, task: d.task, ts: Date.now() }
                }
              } catch {}
              break
            case 'crew_plan':
              try {
                const d = JSON.parse(eventData)
                const init = {}
                for (const s of d.steps || []) {
                  init[s.agent] = { status: 'pending', dept: s.dept, task: s.task, ts: Date.now() }
                }
                memberStatus.value = init
              } catch {}
              break
            default:
              break
          }
        }
        pendingEvent = null
        return
      }

      if (line.startsWith('id:')) {
        const n = parseInt(line.substring(3).trim(), 10)
        if (!Number.isNaN(n)) {
          lastEventId = n
          handlers.onEventId?.(n)
        }
        // id 行后可能还有 event/data，暂存 pending
        pendingEvent = { id: n, event: currentEventType, dataLines: [] }
        return
      }
      if (line.startsWith('event:')) {
        currentEventType = line.substring(6).trim()
        if (pendingEvent) pendingEvent.event = currentEventType
        return
      }
      if (!line.startsWith('data:')) return

      const data = line.substring(5).trim()
      // 累积 data 行（支持多行 data 事件）
      if (pendingEvent) {
        pendingEvent.dataLines.push(data)
        return
      }

      // 直接处理 data 事件
      const eventData = pendingEvent?.dataLines?.join('\n') || data
      switch (currentEventType || 'message') {
        case 'message_think':
          handlers.onThink?.(unescapeSSEString(eventData))
          break
        case 'message':
          handlers.onChunk?.(unescapeSSEString(eventData))
          break
        case 'stream_reset':
          applyStreamReset()
          break
        case 'tool_call':
          try {
            const tcData = JSON.parse(eventData)
            handlers.onToolCall?.(tcData)
            if (tcData.tool === 'Task' && tcData.args) {
              try {
                const args = typeof tcData.args === 'string' ? JSON.parse(tcData.args) : tcData.args
                if (args.subagent_type) {
                  memberStatus.value = { ...memberStatus.value,
                    [args.subagent_type]: { status: 'running', dept: '', task: String(args.description||'').slice(0,60), ts: Date.now() }
                  }
                }
              } catch {}
            }
          } catch (e) { console.error('parse tool_call:', e) }
          break
        case 'tool_result':
          try { handlers.onToolResult?.(JSON.parse(eventData)) } catch (e) { console.error('parse tool_result:', e) }
          break
        case 'meta_info':
          try { handlers.onMetaInfo?.(JSON.parse(eventData)) } catch (e) { console.error('parse meta_info:', e) }
          break
        case 'usage':
          break
        case 'crew_step':
          try {
            const d = JSON.parse(eventData)
            memberStatus.value = {
              ...memberStatus.value,
              [d.agent]: { status: d.status, dept: d.dept, task: d.task, ts: Date.now() }
            }
          } catch {}
          break
        case 'crew_plan':
          try {
            const d = JSON.parse(eventData)
            // 初始化所有成员为 pending
            const init = {}
            for (const s of d.steps || []) {
              init[s.agent] = { status: 'pending', dept: s.dept, task: s.task, ts: Date.now() }
            }
            memberStatus.value = init
          } catch {}
          break
        case 'message_end':
          safeComplete()
          break
        case 'background_done':
          // 子代理完成通知：推 SSE 预览给前端可见
          if (isMineFor(sessionId)) {
            try {
              const d = JSON.parse(eventData)
              const preview = d.result_preview || ''
              if (preview) {
                // 只推送预览，完整结果通过 background_result 事件获取
                console.log('[Background] 任务完成预览:', preview.slice(0, 100))
              }
            } catch (e) {
              console.error('parse background_done:', e)
            }
          }
          break
        case 'background_result':
          // 子代理结果回灌：伪装成 user 消息（用户视角的反馈）
          if (isMineFor(sessionId)) {
            try {
              const d = JSON.parse(eventData)
              const resultText = d.result || ''
              if (resultText) {
                currentMessages.value.push({
                  role: 'user',
                  content: resultText,
                  time: new Date().toISOString(),
                  contentBlocks: [{ type: 'message', content: resultText }]
                })
                saveConversation()
              }
            } catch (e) {
              console.error('parse background_result:', e)
            }
          }
          break
        case 'error':
          handlers.onError?.(unescapeSSEString(eventData))
          break
      }
      currentEventType = null
      pendingEvent = null
    }

    return {
      push(text) {
        buffer += text
        const lines = buffer.split('\n')
        buffer = lines.pop() || ''
        // 如果 buffer 非空且不以完整事件结束，保留以待下一块
        for (const line of lines) processLine(line)
      },
      flush() {
        if (buffer) {
          // 确保最后一行被处理
          processLine(buffer + '\n')
          buffer = ''
        }
        // 若仍有 pending 事件未完成，补充空 data 触发处理
        if (pendingEvent) {
          const eventData = pendingEvent.dataLines.join('\n')
          currentEventType = pendingEvent.event || 'message'
          switch (currentEventType) {
            case 'message_think': handlers.onThink?.(unescapeSSEString(eventData)); break
            case 'message':
              // 检查是否是后台任务结果回灌（以 <background_task_done> 开头）
              if (eventData.includes('<background_task_done>')) {
                if (isMineFor(sessionId)) {
                  try {
                    const match = eventData.match(/<result>\n?(.*?)\n?<\/result>/s)
                    const resultText = match ? match[1].trim() : eventData
                    if (resultText) {
                      currentMessages.value.push({
                        role: 'user',
                        content: resultText,
                        time: new Date().toISOString(),
                        contentBlocks: [{ type: 'message', content: resultText }]
                      })
                      saveConversation()
                    }
                  } catch (e) {
                    console.error('parse background_task_done from message:', e)
                  }
                }
              } else {
                handlers.onChunk?.(unescapeSSEString(eventData)); break
              }
              break
            case 'stream_reset': applyStreamReset(); break
            case 'tool_call':
              try {
                const tcData = JSON.parse(eventData)
                handlers.onToolCall?.(tcData)
              } catch {}
              break
            case 'tool_result':
              try { handlers.onToolResult?.(JSON.parse(eventData)) } catch {}
              break
            case 'meta_info':
              try { handlers.onMetaInfo?.(JSON.parse(eventData)) } catch {}
              break
            case 'compact_summary':
              try { handlers.onCompactSummary?.(JSON.parse(eventData)) } catch {}
              break
            case 'error': handlers.onError?.(unescapeSSEString(eventData)); break
          }
          pendingEvent = null
        }
        safeComplete()
      },
      getLastId: () => lastEventId,
    }
  }

  function getLastSeenEventId() {
    return lastSeenEventId
  }

  // 订阅某会话的事件流（回放 + 实时跟随）。仅本地断开，后端任务继续运行。
  // 网络意外断开时自动重连续播（从已收到的 last_id 继续），最多 5 次。
  async function followChatEvents(sessionId, fromLastId, handlers) {
    if (currentStreamController) {
      currentStreamController.abort()
      currentStreamController = null
    }

    const processor = createSSEProcessor(sessionId, handlers)
    const MAX_RESUME = 5
    let resumeCount = 0
    let cursor = fromLastId

    while (true) {
      try {
        const response = await fetch(
          `/api/chat/events?session_id=${encodeURIComponent(sessionId)}&last_id=${cursor}`,
          authOpts({
            signal: (() => {
              const ac = new AbortController()
              currentStreamController = ac
              return ac.signal
            })(),
          })
        )
        if (!response.body) throw new Error('无法获取事件流')

        // 订阅成功即重置重连计数（每次断开都有完整重试预算）
        resumeCount = 0
        currentStreamController = null

        const reader = response.body.getReader()
        const decoder = new TextDecoder('utf-8')
        while (true) {
          const { done, value } = await reader.read()
          if (done) {
            processor.flush()
            return
          }
          processor.push(decoder.decode(value, { stream: true }))
          cursor = Math.max(cursor, processor.getLastId())
          lastSeenEventId = Math.max(lastSeenEventId, processor.getLastId())
        }
      } catch (err) {
        if (err.name === 'AbortError') {
          console.log('已断开事件流订阅（后端任务不受影响）')
          // Abort 意味着当前任务已结束（用户主动停止/发新消息），必须收尾 isSending
          handlers.onComplete?.()
          return
        }
        resumeCount++
        if (resumeCount > MAX_RESUME) {
          console.error('Event stream error:', err)
          handlers.onError?.('与后端事件流的连接中断，请刷新重试。')
          return
        }
        const waitMs = Math.min(1000 * resumeCount, 5000)
        console.warn(`事件流断开，${waitMs}ms 后第 ${resumeCount}/${MAX_RESUME} 次重连（续传自 id=${cursor}）`)
        await new Promise(r => setTimeout(r, waitMs))
      }
    }
  }

  // 启动后台聊天任务并订阅其事件流
  async function getAIResponseStream(message, sessionId, model, tools, webSearch, onChunk, onComplete, onError, onThink, onToolCall, onToolResult, onMetaInfo, queueIndex = -1) {
    const isOpencode = ['opencode', 'claude', 'codex', 'dsh', 'single'].includes(chatMode.value || 'group')
    const activeMode = (chatMode.value || 'group') === 'group' ? 'group' : (chatMode.value || 'group')
    const endpoint = '/api/chat/start'
    const payload = {
      message: typeof message === 'string' ? message : JSON.stringify(message),
      session_id: sessionId,
      mode: isOpencode ? activeMode : (chatMode.value || 'group'),
      ...(isOpencode
        ? {
            // claude/opencode 模式：走模型网关，提示词由模板/自定义决定，workspace 指定工作目录
            model: model || 'auto',
            ...(ocWorkspace.value.trim() ? { workspace: ocWorkspace.value.trim() } : {}),
            ...(ocInstructions.value.trim()
              ? { system_prompt: ocInstructions.value.trim() }
              : { template: ocTemplate.value || '__none__' }),
          }
        : {
            model,
            tools: Array.isArray(tools) ? tools.map(t => (t && t.id) || t).filter(Boolean) : [],
          }),
      ...(webSearch ? { web_search: true } : {}),
      // 传递推理深度（集团模式和单 Agent 模式都支持）
      ...(globalConfig.value?.agent?.reasoning_effort
        ? { reasoning_effort: globalConfig.value.agent.reasoning_effort }
        : {}),
      // 传递 API 协议（集团模式和单 Agent 模式都支持）
      ...(globalConfig.value?.api_protocol
        ? { api_protocol: globalConfig.value.api_protocol }
        : {}),
      // 传递工作目录：优先使用当前模式下的 workspace 输入框，其次回退到全局配置
      ...((groupWorkspace.value.trim() && chatMode.value === 'group')
        ? { workspace: groupWorkspace.value.trim() }
        : ((!['opencode', 'claude', 'codex', 'dsh', 'single'].includes(chatMode.value) && globalConfig.value?.workspace)
          ? { workspace: globalConfig.value.workspace }
          : {}))
    }

    queueStarting.value = true
    let startResult
    try {
      const res = await fetch(endpoint, authOpts({
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }))
      startResult = await res.json()
    } catch (err) {
      queueStarting.value = false
      console.error('启动后台任务失败:', err)
      if (queueIndex >= 0) {
        const text = typeof message === 'string' ? message : (Array.isArray(message) ? (message.find(i => i.type === 'text')?.text || '') : String(message))
        requeueFailedStart(text, queueIndex, String(err && err.message || err))
        return
      }
      onError('抱歉,连接AI服务时出现错误,请稍后再试。')
      return
    }

    queueStarting.value = false
    if (!startResult.status) {
      const reason = startResult.msg || '启动任务失败'
      if (queueIndex >= 0 && reason.includes('已有任务')) {
        // 队列消息被拒（恢复竞态/重复触发）：放回原位置稍后重试，不打扰用户
        requeueFailedStart(
          typeof message === 'string'
            ? message
            : (Array.isArray(message)
                ? (message.find(i => i.type === 'text')?.text || '')
                : String(message)),
          queueIndex,
          reason,
        )
        return
      }
      if (queueIndex >= 0) {
        // 其他启动失败：同样回队保留内容，但直接提示用户
        requeueFailedStart(
          typeof message === 'string' ? message : String(message),
          queueIndex,
          reason,
        )
        onError(reason)
        return
      }
      onError(reason)
      return
    }
    resetQueueRetryCount()

    // 从头订阅本任务的全部事件（含启动瞬间已产生的事件）
    await followChatEvents(sessionId, -1, {
      onChunk, onComplete, onError, onThink, onToolCall, onToolResult, onMetaInfo,
    })
  }

  // 断开本地事件流订阅（不影响后端任务）
  function abortCurrentRequest() {
    if (currentStreamController) {
      currentStreamController.abort()
      currentStreamController = null
    }
  }

  function closeEventSource() {
    if (eventSourceInstance) {
      eventSourceInstance.close()
      eventSourceInstance = null
    }
  }

  return {
    currentStreamController,
    eventSourceInstance,
    applyStreamReset,
    createSSEProcessor,
    followChatEvents,
    getLastSeenEventId,
    getAIResponseStream,
    abortCurrentRequest,
    closeEventSource,
  }
}

export { createBackgroundChat }
