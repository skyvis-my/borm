import { pgTable, integer, text, index } from 'drizzle-orm/pg-core'
export const notices = pgTable('notices', {
  id: integer('id').primaryKey(),
  title: text('title').notNull(),
  detail: text('detail'),
  priority: integer('priority').default(0)
}, t => [index('notices_title').on(t.title)])
