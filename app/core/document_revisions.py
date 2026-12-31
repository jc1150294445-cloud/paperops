"""文档和片段共用论文级缓存版本，由 PostgreSQL 在写入事务内维护。"""
from psycopg2 import sql


def prepare_document_revisions(cursor):
    # 独立表避免改变 papers 的返回字段。级联删除时不再创建被删项目的版本。
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS paper_document_revisions (
            paper_id INTEGER PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
            version UUID NOT NULL DEFAULT gen_random_uuid()
        )
    """)
    cursor.execute("""
        CREATE OR REPLACE FUNCTION init_paper_revision() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO paper_document_revisions(paper_id) VALUES (NEW.id);
            RETURN NULL;
        END
        $$
    """)
    cursor.execute("DROP TRIGGER IF EXISTS init_document_revision ON papers")
    cursor.execute("""
        CREATE TRIGGER init_document_revision AFTER INSERT ON papers
        FOR EACH ROW EXECUTE FUNCTION init_paper_revision()
    """)
    # 旧库补齐版本，正常重启保留已有编号和缓存。
    cursor.execute("""
        INSERT INTO paper_document_revisions(paper_id)
        SELECT id FROM papers ON CONFLICT (paper_id) DO NOTHING
    """)
    cursor.execute("""
        CREATE OR REPLACE FUNCTION refresh_paper_revisions() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'TRUNCATE' THEN
                UPDATE paper_document_revisions SET version = gen_random_uuid();
            ELSIF TG_OP = 'INSERT' THEN
                UPDATE paper_document_revisions SET version = gen_random_uuid()
                WHERE paper_id IN (SELECT paper_id FROM new_rows);
            ELSIF TG_OP = 'DELETE' THEN
                UPDATE paper_document_revisions SET version = gen_random_uuid()
                WHERE paper_id IN (SELECT paper_id FROM old_rows);
            ELSE
                -- 一条批量语句只更新每篇论文一次，迁移文档时同时刷新来源和目标。
                UPDATE paper_document_revisions SET version = gen_random_uuid()
                WHERE paper_id IN (SELECT paper_id FROM old_rows UNION SELECT paper_id FROM new_rows);
            END IF;
            RETURN NULL;
        END
        $$
    """)
    # PostgreSQL 的新旧行集合需要按事件分别声明。所有 SQL 片段都是固定常量。
    events = {
        "insert": "AFTER INSERT ON {} REFERENCING NEW TABLE AS new_rows",
        "delete": "AFTER DELETE ON {} REFERENCING OLD TABLE AS old_rows",
        "update": "AFTER UPDATE ON {} REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows",
        "truncate": "AFTER TRUNCATE ON {}",
    }
    for table in ("paper_documents", "document_chunks"):
        target = sql.Identifier(table)
        # 卸下旧版全库触发器，保留旧表供回退。新版不再读写该表。
        cursor.execute(sql.SQL("DROP TRIGGER IF EXISTS bump_docs ON {}").format(target))
        for event, clause in events.items():
            name = sql.Identifier("refresh_docs_" + event)
            cursor.execute(sql.SQL("DROP TRIGGER IF EXISTS {} ON {}").format(name, target))
            cursor.execute(sql.SQL("""
                CREATE TRIGGER {} {} FOR EACH STATEMENT
                EXECUTE FUNCTION refresh_paper_revisions()
            """).format(name, sql.SQL(clause).format(target)))
