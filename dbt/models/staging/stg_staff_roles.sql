select
    role_id,
    role_name,
    cast(is_direct_care as boolean) as is_direct_care
from {{ ref('staff_roles') }}
