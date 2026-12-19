<template>
  <div ref="rootRef" class="vml-root" :style="{ height: totalHeight + 'px' }">
    <!-- 上占位：撑起未渲染的更早消息 -->
    <div class="vml-spacer" :style="{ height: topPad + 'px' }"></div>
    <!-- 可视窗口内的消息（key 用数组索引，保证流式更新时就地复用组件） -->
    <MessageItem
      v-for="item in windowItems"
      :key="item.idx"
      :data-idx="item.idx"
      :msg="item.msg"
      :is-last-assistant="item.isLast"
      class="vml-item"
      @copy="$emit('copy', $event)"
      @regenerate="$emit('regenerate', item.idx)"
      @delete="$emit('deleteMessage', item.idx)"
      @edit="$emit('edit', item.idx)"
      @toggle-think="$emit('toggleThink', item.idx)"
      @send-continue="$emit('sendContinue')"
    />
    <!-- 下占位：撑起未渲染的更晚消息 -->
    <div class="vml-spacer" :style="{ height: bottomPad + 'px' }"></div>
  </div>
</template>

<script>
/**
 * 虚拟滚动消息列表（P1-2，方案 A 自研窗口渲染）
 *
 * 设计要点：
 * 1. 外层 .vml-root 用总高度撑起滚动条；上下两个占位 div 撑起未渲染区，
 *    中间只挂载可视区 + buffer 的消息（约 20-30 条），千条消息首屏只渲染窗口内条目。
 * 2. 动态高度：消息高度差异巨大（短文本/长代码/工具卡片/图片），采用
 *    「已渲染记真实高度，未渲染用估算高度」策略：
 *    - ResizeObserver 监听窗口内每个 .vml-item，把真实 offsetHeight 写回 itemHeights
 *    - 未测过高的条目用估算值 EST_ITEM_H（渲染后被真实值覆盖，误差随浏览收敛）
 * 3. key 用数组真实索引而非 msg.id：后端流式更新时 msg.id 可能变化，
 *    索引 key 让窗口内组件就地复用（msg 引用整体替换，内容全量重渲染）。
 * 4. 所有事件回调透传数组真实索引 item.idx（DOM 顺序 ≠ 数组索引）。
 *    DOM 测量回填也走 :idx attr → el.__vmlIdx，不用 querySelectorAll 顺序假设。
 * 5. 与父组件（ChatMain）滚动协议：
 *    - 外层滚动容器仍是原 .chat-messages（其 scroll 监听/forceScrollToBottom 语义不动）
 *    - 父组件在 scroll 回调里调 setViewport(scrollTop, clientH) 转交滚动位置
 *    - 父组件 forceScrollToBottom 改为调 scrollToBottomPosition() 取目标位置后设置 scrollTop
 */
import { ref, reactive, computed, watch, onMounted, onUnmounted, nextTick } from 'vue'
import MessageItem from './MessageItem.vue'

// 单条消息估算高度：渲染后会被 ResizeObserver 测到的真实值覆盖。
// 取中间偏小值（短消息居多）：偏小 → 估算总高偏矮 → 滚动条回缩抖动，偏大则前跳。
const EST_ITEM_H = 80
// 视口上下各多渲染的条目数（缓冲区，保证快速滚动不出白屏）
const OVERSCAN = 8

export default {
  name: 'VirtualMessageList',
  components: { MessageItem },
  props: {
    messages: { type: Array, default: () => [] },
    isLastAssistant: { type: Function, required: true }
  },
  emits: ['copy', 'regenerate', 'deleteMessage', 'edit', 'toggleThink', 'sendContinue'],
  setup(props) {
    const rootRef = ref(null)

    // ---- 高度缓存：index -> 已渲染条目的真实高度 ----
    const itemHeights = reactive({})

    const heightOf = (i) => itemHeights[i] || EST_ITEM_H

    // ---- 前缀和：prefix[i] = 前 i 条累计高度 ----
    // O(n) 全量重算，n=千条级可接受；只在消息数/已测高度变化时触发（watch 驱动），
    // 滚动帧内只做二分 + 少量线性累加，不做 O(n)。
    const prefix = ref([])
    const totalHeight = ref(0)

    function rebuildPrefix() {
      const n = props.messages.length
      const arr = new Array(n + 1)
      arr[0] = 0
      for (let i = 0; i < n; i++) arr[i + 1] = arr[i] + heightOf(i)
      prefix.value = arr
      totalHeight.value = arr[n]
    }

    // ---- 可视窗口 [start, end)：由 scrollTop + 前缀和定位 ----
    const windowStart = ref(0)
    const windowEnd = ref(0)

    function recomputeWindow(scrollTop, clientH) {
      const n = props.messages.length
      if (n === 0) {
        windowStart.value = 0
        windowEnd.value = 0
        return
      }
      const viewH = clientH || 600
      const head = scrollTop || 0
      const tail = head + viewH + EST_ITEM_H // 多留一条余量防边缘裁切
      // 二分找第一条「底边 > head」的消息
      let lo = 0
      let hi = n - 1
      let s = n - 1
      while (lo <= hi) {
        const mid = (lo + hi) >> 1
        if (prefix.value[mid + 1] > head) {
          s = mid
          hi = mid - 1
        } else {
          lo = mid + 1
        }
      }
      // 从 s 向后累计到超过 tail
      let e = s
      let acc = prefix.value[s]
      while (e < n && acc < tail) {
        acc += heightOf(e)
        e++
      }
      windowStart.value = Math.max(0, s - OVERSCAN)
      windowEnd.value = Math.min(n, e + OVERSCAN)
    }

    // ---- 窗口内渲染条目（携带数组真实 idx）----
    const windowItems = computed(() => {
      const out = []
      for (let i = windowStart.value; i < windowEnd.value; i++) {
        out.push({ idx: i, msg: props.messages[i], isLast: props.isLastAssistant(i) })
      }
      return out
    })

    // ---- 上下占位高度 = 前缀和差值 ----
    const topPad = computed(() => prefix.value[windowStart.value] || 0)
    const bottomPad = computed(() => {
      const end = windowEnd.value
      return Math.max(0, totalHeight.value - (prefix.value[end] || 0))
    })

    // ---- 尺寸测量：遍历窗口内 .vml-item，把真实高度写回缓存 ----
    function measureAll() {
      const root = rootRef.value
      if (!root) return
      let changed = false
      for (const el of root.children) {
        if (!el.classList || !el.classList.contains('vml-item')) continue
        const idx = Number(el.getAttribute('data-idx'))
        if (Number.isNaN(idx)) continue
        const h = el.offsetHeight
        if (h > 0 && Math.abs((itemHeights[idx] || 0) - h) > 0.5) {
          itemHeights[idx] = h
          changed = true
        }
      }
      if (changed) {
        rebuildPrefix()
        // 钉底校正：高度回填会改变 totalHeight，若此前视口已在底部
        // （父组件 forceScrollToBottom 用估算总高 scrollTo），回填后底部下移
        // → 视口停在中间。检测到底部锚定则重新钉底一次。
        if (scrollContainer && pinnedBottom) {
          const target = Math.max(0, totalHeight.value - scrollContainer.clientHeight)
          if (Math.abs(scrollContainer.scrollTop - target) > 2) {
            scrollContainer.scrollTop = target
            recomputeWindow(target, scrollContainer.clientHeight)
          }
        }
      }
    }

    // ---- 父组件转交滚动位置（scroll 事件高频，仅重算窗口）----
    let lastScrollTop = 0
    let lastClientH = 0

    function setViewport(scrollTop, clientH) {
      lastScrollTop = scrollTop
      lastClientH = clientH
      recomputeWindow(scrollTop, clientH)
    }

    // ---- 滚动定位：返回目标 scrollTop，由父组件设置 ----
    function scrollToBottomPosition() {
      rebuildPrefix()
      return Math.max(0, totalHeight.value - (lastClientH || 600))
    }

    /**
     * 强制钉底（P1-2 修复）：父组件 forceScrollToBottom 时调用。
     * smooth scroll 动画期间 scroll 事件中 totalHeight 还是估算值（偏小），
     * atBottom=false 会误清 pinnedBottom → 高度回填后不再校正 → 停在中间。
     * 此方法显式置位钉底标记并在真实高度回填（measureAll）后重新钉底。
     */
    function forcePinBottom() {
      pinnedBottom = true
      nextTick(() => {
        measureAll()
        if (scrollContainer) {
          const target = Math.max(0, totalHeight.value - scrollContainer.clientHeight)
          scrollContainer.scrollTop = target
          recomputeWindow(target, scrollContainer.clientHeight)
          // 窗口重算挂载新条目后高度会再次变化，下一帧再校正一次
          requestAnimationFrame(() => {
            measureAll()
            if (scrollContainer && pinnedBottom) {
              const t2 = Math.max(0, totalHeight.value - scrollContainer.clientHeight)
              if (Math.abs(scrollContainer.scrollTop - t2) > 2) {
                scrollContainer.scrollTop = t2
                recomputeWindow(t2, scrollContainer.clientHeight)
              }
            }
          })
        }
      })
    }

    function viewport() {
      return { scrollTop: lastScrollTop, clientH: lastClientH }
    }

    // ---- 消息数组变化：清理失效高度缓存 + 重算 ----
    watch(
      () => props.messages.length,
      (n, old) => {
        if (n < old) {
          // 删除/清空/压缩：清掉 >= n 的缓存避免脏数据（索引语义已变化）
          for (const k of Object.keys(itemHeights)) {
            if (Number(k) >= n) delete itemHeights[k]
          }
        }
        rebuildPrefix()
        nextTick(() => {
          measureAll()
          recomputeWindow(lastScrollTop, lastClientH)
        })
      },
      { immediate: true }
    )

    // ---- 消息内容变化（流式 chunk）：最后一条高度可能变化 ----
    // 窗口含最后一条时由 ResizeObserver 自动捕获；watch 仅兜底重算窗口。
    watch(
      () => props.messages[props.messages.length - 1],
      () => {
        nextTick(() => {
          measureAll()
          recomputeWindow(lastScrollTop, lastClientH)
        })
      }
    )

    // ---- ResizeObserver：观察根容器，尺寸变化即重测（流式增高/图片加载都会触发）----
    let ro = null
    let roPending = false
    let scrollContainer = null
    // 底部锚定标记：贴底时为 true，measureAll 回填高度后自动重新钉底
    let pinnedBottom = true

    function scheduleMeasure() {
      if (roPending) return
      roPending = true
      requestAnimationFrame(() => {
        roPending = false
        measureAll()
      })
    }

    onMounted(() => {
      ro = new ResizeObserver(scheduleMeasure)
      ro.observe(rootRef.value)
      // P1-2 修复：滚动桥接自管。父组件没有调 setViewport（协议未接线），
      // 窗口永远停在初始 [0,0) → 落底后视口全落在 bottomPad 空白区，点开历史会话显示空白。
      // 改为组件自行监听最近滚动容器的 scroll/resize，任何滚动都同步窗口。
      scrollContainer = rootRef.value.closest('.chat-messages')
        || rootRef.value.parentElement
      if (scrollContainer) {
        scrollContainer.addEventListener('scroll', onScroll, { passive: true })
        // 初次以当前滚动位置建窗（父组件加载完消息后 forceScrollToBottom 也会触发 scroll）
        setViewport(scrollContainer.scrollTop, scrollContainer.clientHeight)
      }
    })

    function onScroll() {
      if (!scrollContainer) return
      const { scrollTop, clientHeight, scrollHeight } = scrollContainer
      // 底部锚定：视口贴底（含 30px 容差）时置位，离开底部即解除
      pinnedBottom = scrollHeight - scrollTop - clientHeight < 30
      setViewport(scrollTop, clientHeight)
    }

    onUnmounted(() => {
      if (ro) ro.disconnect()
      if (scrollContainer) scrollContainer.removeEventListener('scroll', onScroll)
    })

    return {
      rootRef,
      windowItems,
      topPad,
      bottomPad,
      totalHeight,
      setViewport,
      scrollToBottomPosition,
      forcePinBottom,
      viewport,
      measureAll
    }
  }
}
</script>

<style scoped>
.vml-root {
  position: relative;
  width: 100%;
}
.vml-spacer {
  width: 100%;
  pointer-events: none;
}
/* 覆盖全局 .message.assistant 的 margin-bottom：窗口化后统一由根容器 gap 控制间距 */
.vml-item {
  margin-bottom: 0;
}
</style>
