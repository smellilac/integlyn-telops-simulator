DO $$
DECLARE
    pwd text := trim(pg_read_file('/run/secrets/runtime'));
BEGIN
    IF pwd !~ '^[A-Za-z0-9]{32,128}$' THEN
        RAISE EXCEPTION 'Invalid runtime file';
    END IF;
    EXECUTE format('CREATE ROLE sim_runtime LOGIN PASSWORD %L', pwd);
END $$;
REVOKE ALL ON DATABASE simulator FROM PUBLIC;
GRANT CONNECT ON DATABASE simulator TO sim_runtime;
