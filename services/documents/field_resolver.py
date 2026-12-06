"""
Field Resolver

Resolves field values from data sources using source path expressions.
Supports dot notation for object properties and bracket notation for arrays.

Source path syntax:
    user.email              -> context['user'].email
    user.full_name          -> f"{context['user'].first_name} {context['user'].last_name}"
    transaction.property_address -> context['transaction'].property_address
    transaction.sellers[0].email -> context['transaction'].sellers[0].email
    form.list_price         -> context['form']['list_price']
    null                    -> None (manual entry)
"""

import logging
import re
from typing import Any, Dict, List, Optional

from .types import DocumentDefinition, FieldDefinition, ResolvedField
from .transforms import apply_transform
from .exceptions import ResolutionError

logger = logging.getLogger(__name__)


def brokerage_defaults(organization):
    """Legal identity explicitly configured for this brokerage."""
    return {
        'broker_name': getattr(organization, 'broker_name', None) or '',
        'broker_license': getattr(organization, 'broker_license_number', None) or '',
        'broker_address': getattr(organization, 'broker_address', None) or '',
    }


def listing_form_values(stored):
    """Read older listing drafts that saved only the printed PDF field names."""
    values = dict(stored or {})
    for field, legacy in [('broker_name', 'broker_printed_name'), ('broker_license', 'broker_license_number')]:
        if legacy in values:
            values.setdefault(field, values[legacy])
    return values


class FieldResolver:
    """
    Resolves field definitions to actual values using a data context.
    
    The context is a dict containing:
        - 'user': Current User object
        - 'transaction': Transaction object
        - 'form': Dict of form field values (from TransactionDocument.field_data)
    """
    
    # Pattern for bracket notation: name[index]
    BRACKET_PATTERN = re.compile(r'^([a-zA-Z_][a-zA-Z0-9_]*)\[(\d+)\]$')
    
    @classmethod
    def resolve(
        cls,
        definition: DocumentDefinition,
        context: Dict[str, Any]
    ) -> List[ResolvedField]:
        """
        Resolve all fields in a document definition.
        
        Args:
            definition: The document definition
            context: Dict with 'user', 'transaction', 'form' keys
            
        Returns:
            List of ResolvedField objects with values populated
        """
        form = context.get('form') or {}
        org = context.get('organization')
        tx_org_id = getattr(context.get('transaction'), 'organization_id', None)
        if tx_org_id is not None and getattr(org, 'id', None) != tx_org_id:
            org = None
        brokerage_fields = listing_form_values(form) if definition.slug == 'listing-agreement' else form
        context = {**context, 'brokerage': {**brokerage_defaults(org), **brokerage_fields}}
        resolved = []
        
        for field_def in definition.fields:
            try:
                resolved_field = cls.resolve_field(field_def, context)
                if (definition.is_pdf_preview and field_def.field_key in form
                        and (field_def.source or '').startswith('user.')):
                    # A saved disclosure identifies the agent who prepared it.
                    resolved_field.value = form[field_def.field_key]
                resolved.append(resolved_field)
            except ResolutionError as e:
                logger.warning(f"Failed to resolve field {field_def.field_key}: {e}")
                # Create a field with None value
                resolved.append(ResolvedField(
                    field_key=field_def.field_key,
                    docuseal_field=field_def.docuseal_field,
                    role_key=field_def.role_key,
                    value=None,
                    is_manual=field_def.source is None
                ))
        
        return resolved
    
    @classmethod
    def resolve_field(
        cls,
        field_def: FieldDefinition,
        context: Dict[str, Any]
    ) -> ResolvedField:
        """
        Resolve a single field definition.
        
        Args:
            field_def: The field definition
            context: Dict with data sources
            
        Returns:
            ResolvedField with value populated, or None value if condition not met
        """
        # Check condition if specified
        if field_def.condition_field and field_def.condition_equals is not None:
            condition_value = cls.resolve_path(field_def.condition_field, context)
            if str(condition_value) != str(field_def.condition_equals):
                # Condition not met - return field with None value (won't be sent)
                logger.debug(f"Condition not met for {field_def.field_key}: {condition_value} != {field_def.condition_equals}")
                return ResolvedField(
                    field_key=field_def.field_key,
                    docuseal_field=field_def.docuseal_field,
                    role_key=field_def.role_key,
                    value=None,
                    is_manual=False
                )
        
        # Check if this is a combined field (multiple sources) - check this FIRST
        # before the "source is None" check since combined fields have sources not source
        if field_def.is_combined:
            return cls.resolve_combined_field(field_def, context)

        # Manual entry fields have no source (and no sources for combined fields)
        if field_def.source is None:
            return ResolvedField(
                field_key=field_def.field_key,
                docuseal_field=field_def.docuseal_field,
                role_key=field_def.role_key,
                value=None,
                is_manual=True
            )

        # An explicit blank clears a provider template default as well.
        if field_def.source.startswith('brokerage.'):
            form = context.get('form') or {}
            value = form.get(field_def.field_key, cls.resolve_path(field_def.source, context))
            return ResolvedField(
                field_key=field_def.field_key,
                docuseal_field=field_def.docuseal_field,
                role_key=field_def.role_key,
                value='' if value is None else str(value),
            )

        # Fixed marks such as checkboxes use the "static:" prefix.
        if field_def.source.startswith('static:'):
            static_value = field_def.source[7:]  # Remove "static:" prefix
            return ResolvedField(
                field_key=field_def.field_key,
                docuseal_field=field_def.docuseal_field,
                role_key=field_def.role_key,
                value=static_value,
                is_manual=False
            )

        # Resolve the source path (single source)
        raw_value = cls.resolve_path(field_def.source, context)

        # Apply transform if specified
        transformed_value = apply_transform(raw_value, field_def.transform)

        return ResolvedField(
            field_key=field_def.field_key,
            docuseal_field=field_def.docuseal_field,
            role_key=field_def.role_key,
            value=transformed_value if transformed_value else None,
            is_manual=False
        )

    @classmethod
    def resolve_combined_field(
        cls,
        field_def: FieldDefinition,
        context: Dict[str, Any]
    ) -> ResolvedField:
        """
        Resolve a combined field with multiple sources.

        Uses the template to combine values from multiple source paths.
        Supports both positional ({0}, {1}) and named ({field_name}) placeholders.

        Args:
            field_def: The field definition with sources and template
            context: Dict with data sources

        Returns:
            ResolvedField with combined and formatted value
        """
        if not field_def.sources or not field_def.template:
            logger.warning(f"Combined field {field_def.field_key} missing sources or template")
            return ResolvedField(
                field_key=field_def.field_key,
                docuseal_field=field_def.docuseal_field,
                role_key=field_def.role_key,
                value=None,
                is_manual=False
            )

        # Resolve all source paths
        resolved_values = []
        named_values = {}

        for source_path in field_def.sources:
            value = cls.resolve_path(source_path, context)
            # Convert None to empty string for template interpolation
            str_value = str(value) if value is not None else ''
            resolved_values.append(str_value)

            # Extract field name for named placeholders (last part of path)
            # e.g., "form.property_city" -> "property_city"
            field_name = source_path.split('.')[-1] if '.' in source_path else source_path
            named_values[field_name] = str_value

        # Apply template interpolation
        combined_value = cls._apply_template(field_def.template, resolved_values, named_values)

        # Apply transform if specified (after combining)
        if field_def.transform:
            combined_value = apply_transform(combined_value, field_def.transform)

        return ResolvedField(
            field_key=field_def.field_key,
            docuseal_field=field_def.docuseal_field,
            role_key=field_def.role_key,
            value=combined_value if combined_value else None,
            is_manual=False
        )

    @classmethod
    def _apply_template(
        cls,
        template: str,
        positional_values: List[str],
        named_values: Dict[str, str]
    ) -> str:
        """
        Apply template interpolation with both positional and named placeholders.

        Supports:
            - Positional: {0}, {1}, {2}
            - Named: {field_name}, {city}, {state}

        Args:
            template: The format template string
            positional_values: List of values for positional placeholders
            named_values: Dict of field_name -> value for named placeholders

        Returns:
            The interpolated string
        """
        result = template

        # First, replace positional placeholders {0}, {1}, etc.
        for i, value in enumerate(positional_values):
            result = result.replace(f'{{{i}}}', value)

        # Then, replace named placeholders {field_name}
        for name, value in named_values.items():
            result = result.replace(f'{{{name}}}', value)

        return result
    
    @classmethod
    def resolve_path(cls, source_path: str, context: Dict[str, Any]) -> Any:
        """
        Resolve a source path to a value.
        
        Args:
            source_path: Path like "user.email" or "transaction.sellers[0].name"
            context: Dict containing data sources
            
        Returns:
            The resolved value, or None if not found
        """
        if not source_path:
            return None
        
        # Split into parts, handling both dot notation and brackets
        parts = cls._parse_path(source_path)
        
        if not parts:
            return None
        
        # Get the root object from context
        root_key = parts[0]
        if root_key not in context:
            logger.debug(f"Root key '{root_key}' not in context")
            return None
        
        # Navigate through the path
        current = context[root_key]
        
        for part in parts[1:]:
            if current is None:
                return None
            
            current = cls._get_value(current, part)
        
        return current
    
    @classmethod
    def _parse_path(cls, path: str) -> List[str]:
        """
        Parse a source path into parts.
        
        Examples:
            "user.email" -> ["user", "email"]
            "transaction.sellers[0].name" -> ["transaction", "sellers[0]", "name"]
        """
        # Split by dots, but preserve bracket notation
        parts = []
        current = ""
        in_bracket = False
        
        for char in path:
            if char == '[':
                in_bracket = True
                current += char
            elif char == ']':
                in_bracket = False
                current += char
            elif char == '.' and not in_bracket:
                if current:
                    parts.append(current)
                current = ""
            else:
                current += char
        
        if current:
            parts.append(current)
        
        return parts
    
    @classmethod
    def _get_value(cls, obj: Any, part: str) -> Any:
        """
        Get a value from an object by property name or index.
        
        Handles:
            - Object attributes (getattr)
            - Dict keys
            - List/tuple indices via bracket notation
            - Special computed properties (full_name, full_address)
        """
        # Check for bracket notation: sellers[0]
        bracket_match = cls.BRACKET_PATTERN.match(part)
        if bracket_match:
            attr_name = bracket_match.group(1)
            index = int(bracket_match.group(2))
            
            # Get the list/collection first
            collection = cls._get_attr_or_key(obj, attr_name)
            if collection is None:
                return None
            
            # Access by index
            try:
                # Handle SQLAlchemy query objects
                if hasattr(collection, 'all'):
                    collection = collection.all()
                
                if isinstance(collection, (list, tuple)) and 0 <= index < len(collection):
                    return collection[index]
                return None
            except (IndexError, TypeError):
                return None
        
        # Handle special computed properties
        if part == 'full_name':
            return cls._get_full_name(obj)
        
        if part == 'full_address':
            return cls._get_full_address(obj)
        
        # Standard attribute/key access
        return cls._get_attr_or_key(obj, part)
    
    @classmethod
    def _get_attr_or_key(cls, obj: Any, key: str) -> Any:
        """Get a value by attribute or dict key."""
        # Try as dict key first (for form data)
        if isinstance(obj, dict):
            return obj.get(key)
        
        # Try as attribute
        if hasattr(obj, key):
            value = getattr(obj, key)
            # Handle callable relationships (SQLAlchemy)
            if callable(value) and not isinstance(value, type):
                try:
                    return value()
                except TypeError:
                    return value
            return value
        
        return None
    
    @classmethod
    def _get_full_name(cls, obj: Any) -> Optional[str]:
        """
        Compute full_name from first_name and last_name.
        
        This is a common computed property for User and Participant objects.
        """
        first = cls._get_attr_or_key(obj, 'first_name') or ''
        last = cls._get_attr_or_key(obj, 'last_name') or ''
        
        # Also try display_name for participants
        if not first and not last:
            display = cls._get_attr_or_key(obj, 'display_name')
            if display:
                return display
        
        full = f"{first} {last}".strip()
        return full if full else None
    
    @classmethod
    def _get_full_address(cls, obj: Any) -> Optional[str]:
        """
        Compute full_address from street_address, city, state, zip_code.
        
        This is a computed property for Transaction objects.
        Returns format: "123 Main St, Austin, TX 78701"
        """
        street = cls._get_attr_or_key(obj, 'street_address') or ''
        city = cls._get_attr_or_key(obj, 'city') or ''
        state = cls._get_attr_or_key(obj, 'state') or 'TX'
        zip_code = cls._get_attr_or_key(obj, 'zip_code') or ''
        
        # Build address parts
        parts = []
        if street:
            parts.append(street)
        
        # City, State Zip
        location_parts = []
        if city:
            location_parts.append(city)
        if state:
            location_parts.append(state)
        
        location = ', '.join(location_parts)
        if zip_code:
            location = f"{location} {zip_code}".strip()
        
        if location:
            parts.append(location)
        
        full = ', '.join(parts)
        return full if full else None
    
    @classmethod
    def resolve_single(cls, source_path: str, context: Dict[str, Any]) -> Any:
        """
        Convenience method to resolve a single source path.
        
        Useful for resolving role email/name sources.
        """
        return cls.resolve_path(source_path, context)

