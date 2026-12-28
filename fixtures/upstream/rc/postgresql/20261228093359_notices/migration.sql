CREATE TABLE "notices" (
	"id" integer PRIMARY KEY,
	"title" text NOT NULL,
	"detail" text,
	"priority" integer DEFAULT 0
);
--> statement-breakpoint
CREATE INDEX "notices_title" ON "notices" ("title");