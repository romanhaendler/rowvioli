-- One grep-able line with the load on the whole container (cgroup v2) and on the database; needs :label. Subtract the _before line from the _after line.
-- cpu, io and memory count the backend, the checkpointer and autovacuum together; mem_peak is a high-water mark of the container and only rises.
\set cpu `awk '/^usage_usec/{print $2}' /sys/fs/cgroup/cpu.stat`
\set rb `awk '{for(i=2;i<=NF;i++) if($i ~ /^rbytes=/){split($i,a,"=");s+=a[2]}} END{print s+0}' /sys/fs/cgroup/io.stat`
\set wb `awk '{for(i=2;i<=NF;i++) if($i ~ /^wbytes=/){split($i,a,"=");s+=a[2]}} END{print s+0}' /sys/fs/cgroup/io.stat`
\set mp `cat /sys/fs/cgroup/memory.peak`
-- statistics are flushed when the backend goes idle after this statement
\o /dev/null
SELECT pg_stat_force_next_flush();
SELECT pg_stat_clear_snapshot();
\o
SELECT format('LOAD label=%s cpu_usec=%s io_rbytes=%s io_wbytes=%s mem_peak=%s temp_bytes=%s temp_files=%s blks_read=%s blks_hit=%s wal_lsn=%s wal_fpi=%s wal_bytes_total=%s',
  :'label', :'cpu', :'rb', :'wb', :'mp', d.temp_bytes, d.temp_files, d.blks_read, d.blks_hit, pg_current_wal_insert_lsn(), w.wal_fpi, w.wal_bytes) AS load_line
  FROM pg_stat_database d, pg_stat_wal w WHERE d.datname = current_database() \gset
\echo :load_line
