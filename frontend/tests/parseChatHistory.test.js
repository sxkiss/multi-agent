/** 单元测试：覆盖主要路径与边界 */
import { describe, it, expect } from 'vitest'
import { parseChatHistory, _truncateHistory } from '../src/utils/parseChatHistory.js'

describe('parseChatHistory', () => {
  it('解析 {chats:[...]} 结构：只保留 user/assistant 消息', () => {
    const out = parseChatHistory({
      chats: [
        { role: 'user', content: '你好', time: '2026-01-01T00:00:00Z' },
        { role: 'system', content: 'should-be-dropped' },
        { role: 'assistant', content: [{ type: 'text', text: '你好！' }], time: '2026-01-01T00:00:01Z' },
      ],
    })
    expect(out).toHaveLength(2)
    expect(out[0]).toMatchObject({ role: 'user', content: '你好' })
    expect(out[1]).toMatchObject({ role: 'assistant', content: '你好！' })
  })

  it('tool 消息 result 回填到最近匹配的未完成 tool_call 块', () => {
    const data = [
      { role: 'user', content: '查天气' },
      { role: 'assistant', tool_calls: [{ id: 'tc1', function: { name: 'getWeather', arguments: '{"city":"SZ"}' } }] },
      { role: 'tool', tool_call_id: 'tc1', content: '晴 25℃' },
    ]
    const out = parseChatHistory(data, [])
    const blocks = out[1].contentBlocks
    const tc = blocks.find(b => b.type === 'tool_call')
    expect(tc).toMatchObject({ tool: 'getWeather', id: 'tc1', status: 'completed', result: '晴 25℃' })
  })

  it('completedToolIds 中的 tool_call 标记为 completed（无 result 时）', () => {
    const data = [
      { role: 'assistant', tool_calls: [{ id: 'tcX', function: { name: 'foo', arguments: '{}' } }] },
    ]
    const out = parseChatHistory(data, ['tcX'])
    const tc = out[0].contentBlocks.find(b => b.type === 'tool_call')
    expect(tc.status).toBe('completed')
    const out2 = parseChatHistory(data, [])
    expect(out2[0].contentBlocks.find(b => b.type === 'tool_call').status).toBe('calling')
  })

  it('assistant reasoning_content 提取为 think 块', () => {
    const data = [
      { role: 'assistant', reasoning_content: '让我想想', content: '答案是 42' },
    ]
    const out = parseChatHistory(data)
    const think = out[0].contentBlocks.find(b => b.type === 'think')
    expect(think).toMatchObject({ content: '让我想想', collapsed: true })
    expect(out[0].content).toBe('答案是 42')
  })

  it('reasoning_content 为分段数组时拼接为纯文本', () => {
    const data = [
      { role: 'assistant', reasoning_content: [{ type: 'text', text: 'a' }, { type: 'other' }, { type: 'text', text: 'b' }], content: 'ok' },
    ]
    const out = parseChatHistory(data)
    expect(out[0].contentBlocks.find(b => b.type === 'think').content).toBe('ab')
  })

  it('超过 200KB 的历史从前面截断并插入 system 提示', () => {
    // 构造 120KB x 3 的消息，总量超过 200KB 上限
    const big = 'x'.repeat(60 * 1024) // content 字节估算 *2 = 120KB
    const data = [
      { role: 'user', content: big },
      { role: 'assistant', content: big },
      { role: 'user', content: big },
    ]
    const out = parseChatHistory(data)
    expect(out[0].role).toBe('system')
    expect(out[0].content).toContain('已省略')
    expect(out.length).toBeGreaterThanOrEqual(2)
  })
})

describe('_truncateHistory', () => {
  it('总量未超限时原样返回', () => {
    const msgs = [{ role: 'user', content: 'hi', contentBlocks: [] }]
    expect(_truncateHistory(msgs, 200 * 1024)).toBe(msgs)
  })

  it('空数组直接返回', () => {
    expect(_truncateHistory([], 100)).toEqual([])
  })

  it('超限时保留最新消息并前置 system 摘要', () => {
    const msgs = [
      { role: 'user', content: 'a'.repeat(500), contentBlocks: [] },
      { role: 'assistant', content: 'b'.repeat(20), contentBlocks: [] },
    ]
    const out = _truncateHistory(msgs, 100) // 上限很小
    expect(out[0].role).toBe('system')
    expect(out[out.length - 1].content).toBe('b'.repeat(20))
  })
})
