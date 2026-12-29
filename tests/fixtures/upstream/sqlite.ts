import { sqliteTable, integer, text, index } from 'drizzle-orm/sqlite-core'
export const notices = sqliteTable('notices', {
  id: integer('id').primaryKey(),
  title: text('title').notNull(),
  detail: text('detail'),
  priority: integer('priority').default(0)
}, t => [index('notices_title').on(t.title)])
