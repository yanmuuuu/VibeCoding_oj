SET @ddl = IF(EXISTS(SELECT 1 FROM information_schema.columns
    WHERE table_schema=DATABASE() AND table_name='submissions' AND column_name='language'),
    'SELECT 1', "ALTER TABLE submissions ADD COLUMN language ENUM('cpp','python','java') NOT NULL DEFAULT 'cpp'");
PREPARE migrate FROM @ddl;
EXECUTE migrate;
DEALLOCATE PREPARE migrate;
