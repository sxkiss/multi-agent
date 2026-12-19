function getTimeAgo(time) {
  if (!time) return ''
  const now = new Date()
  const date = new Date(time)
  const diff = Math.floor((now.getTime() - date.getTime()) / 1000)
  if (diff < 60) return '刚刚'
  if (diff < 3600) return `${Math.floor(diff / 60)}分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)}小时前`
  if (diff < 604800) return `${Math.floor(diff / 86400)}天前`
  return `${date.getMonth() + 1}月${date.getDate()}日`
}

export { getTimeAgo }
