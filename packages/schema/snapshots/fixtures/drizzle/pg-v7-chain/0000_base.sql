CREATE SCHEMA "core";
--> statement-breakpoint
CREATE SCHEMA "reporting";
--> statement-breakpoint
CREATE TYPE "core"."post_state" AS ENUM('draft', 'live', 'archived');--> statement-breakpoint
CREATE TYPE "public"."user_role" AS ENUM('admin', 'moderator', 'member');--> statement-breakpoint
CREATE SEQUENCE "public"."tag_seq" INCREMENT BY 5 MINVALUE 1 MAXVALUE 9223372036854775807 START WITH 100 CACHE 3;--> statement-breakpoint
CREATE ROLE "analyst";--> statement-breakpoint
CREATE TABLE "orgs" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"slug" varchar(64) NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "orgs_slug_len" CHECK (char_length("orgs"."slug") > 0)
);
--> statement-breakpoint
CREATE TABLE "core"."post_tags" (
	"post_id" integer NOT NULL,
	"tag_id" integer NOT NULL,
	CONSTRAINT "post_tags_post_id_tag_id_pk" PRIMARY KEY("post_id","tag_id")
);
--> statement-breakpoint
CREATE TABLE "posts" (
	"id" serial PRIMARY KEY NOT NULL,
	"title" text NOT NULL,
	"slug" text NOT NULL,
	"author_id" uuid,
	"published" boolean DEFAULT false NOT NULL,
	"published_at" timestamp,
	"scheduled_for" timestamp,
	CONSTRAINT "posts_slug_key" UNIQUE("slug"),
	CONSTRAINT "posts_title_len" CHECK (char_length("posts"."title") > 0)
);
--> statement-breakpoint
CREATE TABLE "core"."users" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"email" text NOT NULL,
	"name" varchar(256),
	"org_id" uuid,
	"role" "user_role" DEFAULT 'member' NOT NULL,
	"state" "core"."post_state" DEFAULT 'draft',
	"balance" numeric(10, 2) DEFAULT '0.00' NOT NULL,
	"tags" text[] DEFAULT '{}' NOT NULL,
	"login_count" bigint DEFAULT 0,
	"score_old" integer DEFAULT 1 NOT NULL,
	"updated_at" timestamp (3),
	"full_name" text GENERATED ALWAYS AS (coalesce(name, email)) STORED,
	CONSTRAINT "email_unique" UNIQUE NULLS NOT DISTINCT("email")
);
--> statement-breakpoint
ALTER TABLE "posts" ADD CONSTRAINT "posts_author_id_users_id_fk" FOREIGN KEY ("author_id") REFERENCES "core"."users"("id") ON DELETE set null ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "core"."users" ADD CONSTRAINT "users_org_id_orgs_id_fk" FOREIGN KEY ("org_id") REFERENCES "public"."orgs"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
CREATE UNIQUE INDEX "orgs_slug_idx" ON "orgs" USING btree ("slug");--> statement-breakpoint
CREATE INDEX "posts_author_idx" ON "posts" USING btree ("author_id",lower("title"));--> statement-breakpoint
CREATE INDEX "posts_published_idx" ON "posts" USING btree ("published") WHERE "posts"."published" = true;--> statement-breakpoint
CREATE INDEX "users_name_trgm" ON "core"."users" USING btree (lower("name"));--> statement-breakpoint
CREATE UNIQUE INDEX "users_active_email" ON "core"."users" USING btree ("email") WHERE "core"."users"."role" = 'admin';--> statement-breakpoint
CREATE VIEW "core"."active_users" AS (select id from core.users);--> statement-breakpoint
CREATE MATERIALIZED VIEW "reporting"."user_stats" AS (select 1 as c);