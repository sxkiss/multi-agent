function buildExportFilename(id) {
  return String(id).replace(/[^\w.-]+/g, '_').slice(0, 60)
}

export { buildExportFilename }
